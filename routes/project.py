from datetime import date, timedelta

from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from database import db
from models.agile import Sprint
from models.base import utcnow
from models.project import Goal, Milestone, Project, ProjectMember, ProjectTemplate, PROJECT_PRIORITIES, PROJECT_STATUSES
from models.task import CustomField, Task
from models.user import User
from models.workspace import Team, WorkspaceMembership
from services.permissions import (
    can_access_project,
    can_manage_project,
    permission_required,
    require_workspace,
)
from services.project_service import (
    ProjectError,
    add_project_member,
    create_project,
    delete_project,
    remove_project_member,
    save_project_as_template,
    set_project_status,
    update_project,
)
from services.reporting_service import project_dashboard
from services.task_service import query_tasks
from utils.parsing import clean_text, parse_date, to_int, valid_color

project_bp = Blueprint("project", __name__, url_prefix="/projects")


def _project_or_403(project_id, write=False):
    workspace, membership = require_workspace()
    project = Project.query.filter_by(id=project_id, workspace_id=workspace.id).first_or_404()
    if not can_access_project(project, write=write):
        abort(403)
    return project, membership


def _filters_from_args():
    return {
        "q": request.args.get("q", "").strip(),
        "status": request.args.get("status", "").strip(),
        "priority": request.args.get("priority", "").strip(),
        "assignee_id": request.args.get("assignee_id", "").strip(),
        "label_id": request.args.get("label_id", "").strip(),
        "sort_by": request.args.get("sort_by", "position").strip() or "position",
        "order": request.args.get("order", "asc").strip(),
    }


def _view_context(project):
    workspace = project.workspace
    members = (
        WorkspaceMembership.query.filter_by(workspace_id=workspace.id)
        .join(WorkspaceMembership.user).order_by(User.name).all()
    )
    from models.task import Label
    from services.workflow_service import workspace_statuses

    return {
        "project": project,
        "memberships": members,
        "statuses": workspace_statuses(project.workspace_id),
        "project_labels": Label.query.filter_by(workspace_id=project.workspace_id).order_by(Label.name).all(),
        "sprints": Sprint.query.filter_by(project_id=project.id).order_by(Sprint.start_date.desc()).all(),
        "project_members": [m.user for m in project.members],
    }


@project_bp.route("")
@login_required
def projects():
    workspace, membership = require_workspace()
    from services.project_service import accessible_project_ids

    scope = accessible_project_ids(workspace, current_user, membership)
    query = Project.query.filter(Project.workspace_id == workspace.id)
    if scope is not None:
        query = query.filter(Project.id.in_(scope)) if scope else query.filter(db.false())

    q = request.args.get("q", "").strip()
    if q:
        pattern = f"%{q}%"
        query = query.filter(db.or_(Project.title.ilike(pattern), Project.description.ilike(pattern), Project.key.ilike(pattern)))
    status = request.args.get("status", "").strip()
    if status in PROJECT_STATUSES:
        query = query.filter(Project.status == status)
    elif status != "all":
        query = query.filter(Project.status != "archived")
    priority = request.args.get("priority", "").strip()
    if priority in PROJECT_PRIORITIES:
        query = query.filter(Project.priority == priority)
    sort_by = request.args.get("sort_by", "updated_at")
    if sort_by not in ("updated_at", "deadline", "title", "priority", "created_at"):
        sort_by = "updated_at"
    projects_list = query.order_by(getattr(Project, sort_by).desc() if sort_by != "title" else Project.title.asc()).all()
    teams = {t.id: t for t in workspace.teams}
    return render_template(
        "projects/list.html",
        projects=projects_list,
        teams=teams,
        filters={"q": q, "status": status, "priority": priority, "sort_by": sort_by},
    )


@project_bp.route("/new", methods=["GET", "POST"])
@login_required
@permission_required("project.create")
def create():
    workspace, membership = require_workspace()
    templates = ProjectTemplate.query.filter(
        db.or_(ProjectTemplate.workspace_id == workspace.id, ProjectTemplate.workspace_id.is_(None))
    ).order_by(ProjectTemplate.name).all()
    memberships = (
        WorkspaceMembership.query.filter_by(workspace_id=workspace.id)
        .join(WorkspaceMembership.user).order_by(User.name).all()
    )
    if request.method == "POST":
        template = None
        template_id = to_int(request.form.get("template_id"))
        if template_id:
            template = ProjectTemplate.query.filter(
                ProjectTemplate.id == template_id,
                db.or_(ProjectTemplate.workspace_id == workspace.id, ProjectTemplate.workspace_id.is_(None)),
            ).first()
        data = {
            "title": request.form.get("title"),
            "key": request.form.get("key"),
            "description": request.form.get("description"),
            "status": request.form.get("status", "planning"),
            "priority": request.form.get("priority", "medium"),
            "color": request.form.get("color"),
            "start_date": request.form.get("start_date"),
            "deadline": request.form.get("deadline"),
            "owner_id": request.form.get("owner_id"),
            "team_id": request.form.get("team_id"),
            "is_private": request.form.get("is_private") == "on",
            "member_ids": request.form.getlist("member_ids"),
        }
        try:
            project = create_project(workspace, data, current_user, template=template)
        except ProjectError as exc:
            flash(str(exc), "error")
            return render_template(
                "projects/form.html", templates=templates, memberships=memberships,
                teams=workspace.teams, form=request.form,
            )
        flash(f"Project '{project.title}' created.", "success")
        return redirect(url_for("project.overview", project_id=project.id))
    return render_template(
        "projects/form.html", templates=templates, memberships=memberships, teams=workspace.teams, form={},
    )


@project_bp.route("/<int:project_id>")
@login_required
def overview(project_id):
    project, membership = _project_or_403(project_id)
    dashboard = project_dashboard(project)
    return render_template("projects/overview.html", **dashboard, can_manage=can_manage_project(project))


@project_bp.route("/<int:project_id>/edit", methods=["POST"])
@login_required
def edit(project_id):
    project, _ = _project_or_403(project_id, write=True)
    if not can_manage_project(project):
        abort(403)
    data = {}
    for field in ("title", "key", "description", "status", "priority", "color", "start_date", "deadline", "owner_id", "team_id"):
        if field in request.form:
            data[field] = request.form.get(field)
    if "is_private" in request.form or request.form.get("edit_settings"):
        data["is_private"] = request.form.get("is_private") == "on"
    try:
        update_project(project, data, current_user)
    except ProjectError as exc:
        flash(str(exc), "error")
    else:
        flash("Project updated.", "success")
    return redirect(url_for("project.settings", project_id=project.id))


@project_bp.route("/<int:project_id>/settings")
@login_required
def settings(project_id):
    project, _ = _project_or_403(project_id)
    if not can_access_project(project, write=True):
        abort(403)
    if not can_manage_project(project):
        abort(403)
    memberships = (
        WorkspaceMembership.query.filter_by(workspace_id=project.workspace_id)
        .join(WorkspaceMembership.user).order_by(User.name).all()
    )
    custom_fields = CustomField.query.filter(
        CustomField.workspace_id == project.workspace_id,
        db.or_(CustomField.project_id == project.id, CustomField.project_id.is_(None)),
    ).order_by(CustomField.position).all()
    return render_template(
        "projects/settings.html",
        project=project,
        memberships=memberships,
        custom_fields=custom_fields,
        teams=project.workspace.teams,
    )


@project_bp.route("/<int:project_id>/archive", methods=["POST"])
@login_required
@permission_required("project.archive")
def archive(project_id):
    project, _ = _project_or_403(project_id)
    if not can_manage_project(project):
        abort(403)
    set_project_status(project, "archived", current_user)
    flash("Project archived.", "success")
    return redirect(url_for("project.projects"))


@project_bp.route("/<int:project_id>/restore", methods=["POST"])
@login_required
def restore(project_id):
    project, _ = _project_or_403(project_id)
    if not can_manage_project(project):
        abort(403)
    set_project_status(project, "active", current_user)
    flash("Project restored.", "success")
    return redirect(url_for("project.overview", project_id=project.id))


@project_bp.route("/<int:project_id>/delete", methods=["POST"])
@login_required
@permission_required("project.delete")
def delete(project_id):
    project, _ = _project_or_403(project_id)
    if not can_manage_project(project):
        abort(403)
    name = project.title
    delete_project(project, current_user)
    flash(f"Project '{name}' deleted.", "success")
    return redirect(url_for("project.projects"))


@project_bp.route("/<int:project_id>/members", methods=["POST"])
@login_required
def add_member(project_id):
    project, _ = _project_or_403(project_id, write=True)
    if not can_manage_project(project):
        abort(403)
    try:
        add_project_member(project, to_int(request.form.get("user_id")), request.form.get("role", "member"), current_user)
    except ProjectError as exc:
        flash(str(exc), "error")
    else:
        flash("Project member added.", "success")
    return redirect(url_for("project.settings", project_id=project.id))


@project_bp.route("/<int:project_id>/members/<int:user_id>/remove", methods=["POST"])
@login_required
def remove_member(project_id, user_id):
    project, _ = _project_or_403(project_id, write=True)
    if not can_manage_project(project):
        abort(403)
    member = project.member_for(user_id)
    if member is None:
        flash("This user is not a project member.", "error")
    else:
        try:
            remove_project_member(project, member, current_user)
        except ProjectError as exc:
            flash(str(exc), "error")
        else:
            flash("Project member removed.", "success")
    return redirect(url_for("project.settings", project_id=project.id))


@project_bp.route("/<int:project_id>/template/save", methods=["POST"])
@login_required
def save_template(project_id):
    project, _ = _project_or_403(project_id)
    if not can_manage_project(project):
        abort(403)
    try:
        template = save_project_as_template(project, request.form.get("name", ""), current_user)
    except ProjectError as exc:
        flash(str(exc), "error")
    else:
        flash(f"Template '{template.name}' saved to workspace settings.", "success")
    return redirect(url_for("project.settings", project_id=project.id))


@project_bp.route("/<int:project_id>/custom-fields", methods=["POST"])
@login_required
def create_custom_field(project_id):
    project, _ = _project_or_403(project_id)
    if not can_manage_project(project):
        abort(403)
    name = clean_text(request.form.get("name"), 80)
    field_type = request.form.get("field_type", "text")
    if not name or field_type not in ("text", "number", "date", "select"):
        flash("Enter a field name and a supported type.", "error")
        return redirect(url_for("project.settings", project_id=project.id))
    last = CustomField.query.filter_by(workspace_id=project.workspace_id).order_by(CustomField.position.desc()).first()
    field = CustomField(
        workspace_id=project.workspace_id,
        project_id=project.id,
        name=name,
        field_type=field_type,
        options=clean_text(request.form.get("options"), 500) or None,
        position=(last.position + 1) if last else 0,
    )
    db.session.add(field)
    db.session.commit()
    flash("Custom field created.", "success")
    return redirect(url_for("project.settings", project_id=project.id))


@project_bp.route("/<int:project_id>/custom-fields/<int:field_id>/delete", methods=["POST"])
@login_required
def delete_custom_field(project_id, field_id):
    project, _ = _project_or_403(project_id)
    if not can_manage_project(project):
        abort(403)
    field = CustomField.query.filter_by(id=field_id, workspace_id=project.workspace_id).first_or_404()
    db.session.delete(field)
    db.session.commit()
    flash("Custom field deleted.", "success")
    return redirect(url_for("project.settings", project_id=project.id))


# ---------------------------------------------------------------- project views

def _view_filters():
    filters = _filters_from_args()
    return filters


@project_bp.route("/<int:project_id>/board")
@login_required
def board(project_id):
    project, _ = _project_or_403(project_id)
    filters = _view_filters()
    filters["project_id"] = project.id
    filters["sort_by"] = filters.get("sort_by") or "position"
    tasks = query_tasks(project.workspace_id, filters).limit(600).all()
    context = _view_context(project)
    group_by = request.args.get("group_by", "status")
    if group_by not in ("status", "assignee", "priority"):
        group_by = "status"
    columns = []
    if group_by == "status":
        for status in context["statuses"]:
            columns.append({
                "key": status.key, "name": status.name, "color": status.color,
                "tasks": [t for t in tasks if t.status == status.key],
            })
    elif group_by == "priority":
        for key in ("urgent", "high", "medium", "low"):
            columns.append({
                "key": key, "name": key.title(), "color": "#8a8f98",
                "tasks": [t for t in tasks if t.priority == key],
            })
    else:
        for membership in context["memberships"]:
            columns.append({
                "key": str(membership.user_id), "name": membership.user.name, "color": "#8a8f98",
                "tasks": [t for t in tasks if membership.user_id in ({t.assigned_to} | {a.id for a in t.assignees})],
            })
        columns.append({
            "key": "none", "name": "Unassigned", "color": "#8a8f98",
            "tasks": [t for t in tasks if not t.assigned_to and not t.assignees],
        })
    return render_template(
        "projects/board.html", columns=columns, filters=filters, group_by=group_by, **context,
    )


@project_bp.route("/<int:project_id>/list")
@login_required
def list_view(project_id):
    project, _ = _project_or_403(project_id)
    filters = _view_filters()
    filters["project_id"] = project.id
    tasks = query_tasks(project.workspace_id, filters).limit(1000).all()
    return render_template("projects/list_view.html", tasks=tasks, filters=filters, **_view_context(project))


@project_bp.route("/<int:project_id>/table")
@login_required
def table(project_id):
    project, _ = _project_or_403(project_id)
    filters = _view_filters()
    filters["project_id"] = project.id
    page = max(1, request.args.get("page", 1, type=int))
    per_page = min(100, max(10, request.args.get("per_page", 25, type=int)))
    query = query_tasks(project.workspace_id, filters)
    pagination = query.paginate(page=page, per_page=per_page, error_out=False)
    return render_template(
        "projects/table.html", pagination=pagination, tasks=pagination.items,
        filters=filters, per_page=per_page, **_view_context(project),
    )


@project_bp.route("/<int:project_id>/calendar")
@login_required
def calendar(project_id):
    import calendar as pycalendar

    project, _ = _project_or_403(project_id)
    today = utcnow().date()
    year = request.args.get("year", today.year, type=int)
    month = request.args.get("month", today.month, type=int)
    if month < 1 or month > 12:
        month = today.month
    if year < 2000 or year > 2100:
        year = today.year
    filters = _view_filters()
    filters["project_id"] = project.id
    query = query_tasks(project.workspace_id, filters)
    first_day = date(year, month, 1)
    last_day = date(year, month, pycalendar.monthrange(year, month)[1])
    from datetime import datetime, time

    month_tasks = (
        query.filter(
            Task.due_date.isnot(None),
            Task.due_date >= datetime.combine(first_day, time(0, 0)),
            Task.due_date <= datetime.combine(last_day, time(23, 59, 59)),
        )
        .order_by(Task.due_date.asc())
        .all()
    )
    tasks_by_day = {}
    for task in month_tasks:
        tasks_by_day.setdefault(task.due_date.date().isoformat(), []).append(task)
    cal = pycalendar.Calendar(firstweekday=project.workspace.week_start if project.workspace else 0)
    weeks = cal.monthdatescalendar(year, month)
    prev_month = (first_day - timedelta(days=1))
    next_month = (last_day + timedelta(days=1))
    return render_template(
        "projects/calendar.html", year=year, month=month,
        month_name=pycalendar.month_name[month], weeks=weeks, tasks_by_day=tasks_by_day,
        today=today, prev_year=prev_month.year, prev_month=prev_month.month,
        next_year=next_month.year, next_month=next_month.month, filters=filters,
        **_view_context(project),
    )


@project_bp.route("/<int:project_id>/timeline")
@login_required
def timeline(project_id):
    return _timeline(project_id, mode="timeline")


@project_bp.route("/<int:project_id>/gantt")
@login_required
def gantt(project_id):
    return _timeline(project_id, mode="gantt")


def _timeline(project_id, mode):
    project, _ = _project_or_403(project_id)
    filters = _view_filters()
    filters["project_id"] = project.id
    filters["sort_by"] = "due_date"
    filters["order"] = "asc"
    tasks = query_tasks(project.workspace_id, filters).limit(300).all()
    today = utcnow().date()
    dated = []
    for task in tasks:
        start = (task.start_date or task.created_at).date()
        end = task.due_date.date() if task.due_date else start
        if end < start:
            start, end = end, start
        dated.append({"task": task, "start": start, "end": end})
    starts = [item["start"] for item in dated] + [project.start_date] if project.start_date else [item["start"] for item in dated]
    ends = [item["end"] for item in dated] + [project.deadline] if project.deadline else [item["end"] for item in dated]
    if not starts or not ends:
        window_start = today - timedelta(days=7)
        window_end = today + timedelta(days=21)
    else:
        window_start = min(starts + [today]) - timedelta(days=3)
        window_end = max(ends + [today]) + timedelta(days=3)
    total_days = max(1, (window_end - window_start).days + 1)
    if total_days > 400:
        window_end = window_start + timedelta(days=399)
        total_days = 400
    rows = []
    for item in dated:
        offset = (item["start"] - window_start).days
        span = max(1, (item["end"] - item["start"]).days + 1)
        clamped_offset = max(0, offset)
        span = min(span, total_days - clamped_offset) if clamped_offset < total_days else 1
        rows.append({
            "task": item["task"],
            "left": round(clamped_offset * 100 / total_days, 2),
            "width": round(max(span, 1) * 100 / total_days, 2),
            "start": item["start"],
            "end": item["end"],
        })
    months = []
    cursor = window_start.replace(day=1)
    while cursor <= window_end:
        next_month_date = (cursor.replace(day=28) + timedelta(days=4)).replace(day=1)
        seg_start = max(cursor, window_start)
        seg_end = min(next_month_date - timedelta(days=1), window_end)
        left = (seg_start - window_start).days * 100 / total_days
        width = ((seg_end - seg_start).days + 1) * 100 / total_days
        months.append({"label": cursor.strftime("%b %Y"), "left": round(left, 2), "width": round(width, 2)})
        cursor = next_month_date
    today_left = (today - window_start).days * 100 / total_days if window_start <= today <= window_end else None
    milestones = [
        {
            "milestone": m,
            "left": round((m.due_date - window_start).days * 100 / total_days, 2) if m.due_date and window_start <= m.due_date <= window_end else None,
        }
        for m in project.milestones
    ]
    return render_template(
        "projects/timeline.html", rows=rows, months=months, mode=mode,
        total_days=total_days, window_start=window_start, window_end=window_end,
        today=today, today_left=today_left, milestones=milestones, filters=filters,
        **_view_context(project),
    )
