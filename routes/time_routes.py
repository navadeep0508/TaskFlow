from datetime import timedelta

from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from database import db
from models.agile import TimeEntry
from models.base import utcnow
from models.project import Project
from models.task import Task
from services.permissions import (
    can_access_project,
    can_manage_project,
    has_permission,
    permission_required,
    require_workspace,
)
from services.project_service import accessible_project_ids
from services.reporting_service import reports_overview, workload_report
from services.serializers import time_entry_to_dict
from services.time_service import (
    TimeError,
    add_manual_entry,
    delete_entry,
    start_timer,
    stop_timer,
    time_entries_query,
    time_report,
    update_entry,
)
from services.task_service import query_tasks
from utils.parsing import parse_date_range, to_int

time_bp = Blueprint("time", __name__)


def wants_json():
    return request.is_json or request.headers.get("X-Requested-With") == "XMLHttpRequest"


@time_bp.route("/time-tracking")
@login_required
def time_tracking_redirect():
    return redirect(url_for("time.tracker"))


@time_bp.route("/time")
@login_required
@permission_required("time.log")
def tracker():
    workspace, _ = require_workspace()
    scope = accessible_project_ids(workspace, current_user, getattr(g, "membership", None))
    entries = (
        time_entries_query(workspace.id, user_id=current_user.id)
        .order_by(TimeEntry.started_at.desc())
        .limit(60)
        .all()
    )
    today = utcnow().date()
    week_start = today - timedelta(days=today.weekday())
    weekly = time_report(workspace.id, week_start, today, user_id=current_user.id)
    projects_query = Project.query.filter(Project.workspace_id == workspace.id, Project.status != "archived")
    if scope is not None:
        projects_query = projects_query.filter(Project.id.in_(scope)) if scope else projects_query.filter(db.false())
    projects = projects_query.order_by(Project.title).all()
    tasks = query_tasks(workspace.id, {"category": "open", "sort_by": "updated_at", "order": "desc"}, accessible_project_ids=scope).limit(150).all()
    running = next((e for e in entries if e.is_running), None)
    return render_template(
        "time/tracker.html",
        running=running,
        entries=[e for e in entries if not e.is_running],
        projects=projects,
        tasks=tasks,
        weekly=weekly,
        week_start=week_start,
        today=today,
    )


@time_bp.route("/time/start", methods=["POST"])
@login_required
@permission_required("time.log")
def timer_start():
    workspace, _ = require_workspace()
    data = request.get_json(silent=True) or request.form
    task_id = to_int(data.get("task_id"))
    task = None
    if task_id:
        task = Task.query.filter_by(id=task_id, workspace_id=workspace.id).first()
        if task is None:
            if wants_json():
                return jsonify({"error": {"code": "not_found", "message": "Task not found."}}), 404
            flash("Task not found.", "error")
            return redirect(request.referrer or url_for("time.tracker"))
        if not can_access_project(task.project, write=True):
            abort(403)
    note = data.get("note")
    try:
        entry = start_timer(current_user, workspace, task=task, note=note)
    except TimeError as exc:
        if wants_json():
            return jsonify({"error": {"code": "validation_error", "message": str(exc)}}), 400
        flash(str(exc), "error")
        return redirect(request.referrer or url_for("time.tracker"))
    if wants_json():
        return jsonify({"data": time_entry_to_dict(entry)}), 201
    flash("Timer started.", "success")
    next_url = request.form.get("next") or request.referrer
    if next_url and next_url.startswith("/"):
        return redirect(next_url)
    return redirect(url_for("time.tracker"))


@time_bp.route("/time/stop", methods=["POST"])
@login_required
@permission_required("time.log")
def timer_stop():
    workspace, _ = require_workspace()
    try:
        entry = stop_timer(current_user, workspace)
    except TimeError as exc:
        if wants_json():
            return jsonify({"error": {"code": "validation_error", "message": str(exc)}}), 400
        flash(str(exc), "error")
        return redirect(request.referrer or url_for("time.tracker"))
    if wants_json():
        return jsonify({"data": time_entry_to_dict(entry)})
    flash(f"Timer stopped at {entry.hours}h.", "success")
    next_url = request.form.get("next") or request.referrer
    if next_url and next_url.startswith("/"):
        return redirect(next_url)
    return redirect(url_for("time.tracker"))


@time_bp.route("/time/manual", methods=["POST"])
@login_required
@permission_required("time.log")
def manual_entry():
    workspace, _ = require_workspace()
    user_id = to_int(request.form.get("user_id"), current_user.id)
    if user_id != current_user.id:
        if not has_permission("time.edit_others"):
            abort(403)
        from models.user import User

        target_user = db.session.get(User, user_id)
        if target_user is None or workspace.membership_for(user_id) is None:
            flash("User is not a workspace member.", "error")
            return redirect(request.referrer or url_for("time.tracker"))
    else:
        target_user = current_user
    data = {
        "task_id": request.form.get("task_id") or None,
        "project_id": request.form.get("project_id") or None,
        "work_date": request.form.get("work_date"),
        "hours": request.form.get("hours"),
        "duration_minutes": request.form.get("duration_minutes"),
        "note": request.form.get("note"),
    }
    if data["task_id"]:
        task = Task.query.filter_by(id=to_int(data["task_id"]), workspace_id=workspace.id).first()
        if task is None or not can_access_project(task.project, write=True):
            abort(403)
    try:
        add_manual_entry(target_user, workspace, data, actor=current_user)
    except TimeError as exc:
        if wants_json():
            return jsonify({"error": {"code": "validation_error", "message": str(exc)}}), 400
        flash(str(exc), "error")
        return redirect(request.referrer or url_for("time.tracker"))
    if wants_json():
        return jsonify({"data": {"created": True}}), 201
    flash("Time entry added.", "success")
    return redirect(request.referrer or url_for("time.tracker"))


def _entry_or_403(entry_id, write=False):
    workspace, _ = require_workspace()
    entry = TimeEntry.query.filter_by(id=entry_id, workspace_id=workspace.id).first_or_404()
    if write:
        if entry.is_running:
            abort(400)
        if entry.user_id != current_user.id and not has_permission("time.edit_others"):
            abort(403)
    else:
        if entry.user_id != current_user.id and not has_permission("time.edit_others"):
            abort(403)
    return entry


@time_bp.route("/time/entries/<int:entry_id>/update", methods=["POST"])
@login_required
@permission_required("time.log")
def entry_update(entry_id):
    entry = _entry_or_403(entry_id, write=True)
    try:
        update_entry(entry, {
            "duration_minutes": request.form.get("duration_minutes"),
            "hours": request.form.get("hours"),
            "note": request.form.get("note"),
        }, current_user)
    except TimeError as exc:
        db.session.rollback()
        flash(str(exc), "error")
    else:
        flash("Time entry updated.", "success")
    return redirect(request.referrer or url_for("time.tracker"))


@time_bp.route("/time/entries/<int:entry_id>/delete", methods=["POST"])
@login_required
@permission_required("time.log")
def entry_delete(entry_id):
    entry = _entry_or_403(entry_id, write=True)
    delete_entry(entry, current_user)
    if wants_json():
        return jsonify({"data": {"deleted": True}})
    flash("Time entry deleted.", "success")
    return redirect(request.referrer or url_for("time.tracker"))


@time_bp.route("/projects/<int:project_id>/time")
@login_required
def project_time(project_id):
    workspace, membership = require_workspace()
    project = Project.query.filter_by(id=project_id, workspace_id=workspace.id).first_or_404()
    if not can_access_project(project):
        abort(403)
    start, end = parse_date_range(request.args, default_days=30)
    report = time_report(workspace.id, start, end, project_id=project.id)
    estimate = sum((t.estimate_hours or 0) for t in Task.query.filter_by(project_id=project.id, archived_at=None, is_template=False).all())
    return render_template("projects/time.html", project=project, report=report, estimate=estimate)


@time_bp.route("/workload")
@login_required
@permission_required("report.view")
def workload():
    workspace, membership = require_workspace()
    scope_ids = accessible_project_ids(workspace, current_user, membership)
    start, end = parse_date_range(request.args, default_days=6)
    project_id = to_int(request.args.get("project_id"))
    team_id = to_int(request.args.get("team_id"))
    scope = {"workspace_id": workspace.id, "ids": scope_ids}
    if project_id:
        project = Project.query.filter_by(id=project_id, workspace_id=workspace.id).first()
        if project is None or not can_access_project(project):
            abort(403)
        scope = {"workspace_id": workspace.id, "ids": [project.id]}
    data = workload_report(workspace, scope, start, end, team_id=team_id)
    projects_query = Project.query.filter(Project.workspace_id == workspace.id, Project.status != "archived")
    if scope_ids is not None:
        projects_query = projects_query.filter(Project.id.in_(scope_ids)) if scope_ids else projects_query.filter(db.false())
    return render_template(
        "workload/index.html",
        workload=data,
        start=start,
        end=end,
        projects=projects_query.order_by(Project.title).all(),
        teams=workspace.teams,
        selected_project=project_id,
        selected_team=team_id,
    )


@time_bp.route("/reports")
@login_required
@permission_required("report.view")
def reports():
    workspace, membership = require_workspace()
    start, end = parse_date_range(request.args, default_days=30)
    data = reports_overview(workspace, current_user, membership, start, end)
    project_id = to_int(request.args.get("project_id"))
    if project_id:
        project = Project.query.filter_by(id=project_id, workspace_id=workspace.id).first()
        if project is None or not can_access_project(project):
            abort(403)
    scope_ids = accessible_project_ids(workspace, current_user, membership)
    projects_query = Project.query.filter(Project.workspace_id == workspace.id)
    if scope_ids is not None:
        projects_query = projects_query.filter(Project.id.in_(scope_ids)) if scope_ids else projects_query.filter(db.false())
    data.setdefault("start", start)
    data.setdefault("end", end)
    return render_template(
        "reports/index.html",
        projects=projects_query.order_by(Project.title).all(),
        selected_project=project_id or 0,
        **data,
    )
