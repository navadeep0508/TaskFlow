from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from database import db
from models.agile import Sprint
from models.base import utcnow
from models.project import Goal, Milestone, Project
from models.task import Task
from models.user import User
from services.permissions import (
    can_access_project,
    can_manage_project,
    has_permission,
    permission_required,
    require_workspace,
)
from services.planning_service import (
    PlanningError,
    complete_sprint,
    create_goal,
    create_milestone,
    create_sprint,
    delete_goal,
    delete_milestone,
    delete_sprint,
    roadmap,
    set_milestone_completed,
    sprint_report,
    start_sprint,
    update_goal,
    update_milestone,
    update_sprint,
)
from services.project_service import accessible_project_ids
from services.task_service import query_tasks
from utils.parsing import to_int

planning_bp = Blueprint("planning", __name__)


def _project(project_id, write=False):
    workspace, _ = require_workspace()
    project = Project.query.filter_by(id=project_id, workspace_id=workspace.id).first_or_404()
    if not can_access_project(project, write=write):
        abort(403)
    return project


def _require_manager(project):
    if not can_manage_project(project):
        abort(403)


@planning_bp.route("/projects/<int:project_id>/milestones")
@login_required
def milestones(project_id):
    project = _project(project_id)
    return render_template(
        "projects/milestones.html",
        project=project,
        milestones=project.milestones,
        can_manage=can_manage_project(project),
    )


@planning_bp.route("/projects/<int:project_id>/milestones", methods=["POST"])
@login_required
@permission_required("milestone.manage")
def milestone_create(project_id):
    project = _project(project_id, write=True)
    _require_manager(project)
    try:
        create_milestone(project, {
            "title": request.form.get("title"),
            "description": request.form.get("description"),
            "due_date": request.form.get("due_date"),
        }, current_user)
    except PlanningError as exc:
        flash(str(exc), "error")
    else:
        flash("Milestone created.", "success")
    return redirect(url_for("planning.milestones", project_id=project.id))


@planning_bp.route("/milestones/<int:milestone_id>/update", methods=["POST"])
@login_required
@permission_required("milestone.manage")
def milestone_update(milestone_id):
    workspace, _ = require_workspace()
    milestone = Milestone.query.filter_by(id=milestone_id).join(Milestone.project).filter(Project.workspace_id == workspace.id).first_or_404()
    _require_manager(milestone.project)
    try:
        update_milestone(milestone, {
            "title": request.form.get("title"),
            "description": request.form.get("description"),
            "due_date": request.form.get("due_date"),
        }, current_user)
    except PlanningError as exc:
        flash(str(exc), "error")
    else:
        flash("Milestone updated.", "success")
    return redirect(url_for("planning.milestones", project_id=milestone.project_id))


@planning_bp.route("/milestones/<int:milestone_id>/toggle", methods=["POST"])
@login_required
@permission_required("milestone.manage")
def milestone_toggle(milestone_id):
    workspace, _ = require_workspace()
    milestone = Milestone.query.filter_by(id=milestone_id).join(Milestone.project).filter(Project.workspace_id == workspace.id).first_or_404()
    _require_manager(milestone.project)
    set_milestone_completed(milestone, milestone.completed_at is None, current_user)
    flash("Milestone updated.", "success")
    return redirect(url_for("planning.milestones", project_id=milestone.project_id))


@planning_bp.route("/milestones/<int:milestone_id>/delete", methods=["POST"])
@login_required
@permission_required("milestone.manage")
def milestone_delete(milestone_id):
    workspace, _ = require_workspace()
    milestone = Milestone.query.filter_by(id=milestone_id).join(Milestone.project).filter(Project.workspace_id == workspace.id).first_or_404()
    _require_manager(milestone.project)
    project_id = milestone.project_id
    delete_milestone(milestone, current_user)
    flash("Milestone deleted.", "success")
    return redirect(url_for("planning.milestones", project_id=project_id))


@planning_bp.route("/projects/<int:project_id>/roadmap")
@login_required
def roadmap_view(project_id):
    project = _project(project_id)
    workspace = project.workspace
    scope = accessible_project_ids(workspace, current_user, getattr(g, "membership", None))
    projects = [project]
    if scope is None:
        projects = Project.query.filter(Project.workspace_id == workspace.id, Project.status != "archived").all()
    else:
        projects = Project.query.filter(Project.workspace_id == workspace.id, Project.id.in_(scope)).all() if scope else [project]
    entries = roadmap(projects)
    goals = Goal.query.filter_by(workspace_id=workspace.id).order_by(Goal.due_date.asc().nullslast(), Goal.id.desc()).all()
    memberships = workspace.memberships
    return render_template(
        "projects/roadmap.html",
        project=project,
        entries=entries,
        goals=goals,
        memberships=memberships,
        can_manage=can_manage_project(project),
    )


@planning_bp.route("/goals", methods=["GET", "POST"])
@login_required
def goals(workspace_only=None):
    workspace, _ = require_workspace()
    if request.method == "POST":
        if not has_permission("goal.manage"):
            abort(403)
        project_id = to_int(request.form.get("project_id"))
        project = Project.query.filter_by(id=project_id, workspace_id=workspace.id).first() if project_id else None
        if project and not can_manage_project(project):
            abort(403)
        try:
            create_goal(workspace, project, {
                "title": request.form.get("title"),
                "description": request.form.get("description"),
                "owner_id": request.form.get("owner_id"),
                "target_value": request.form.get("target_value"),
                "current_value": request.form.get("current_value"),
                "unit": request.form.get("unit"),
                "due_date": request.form.get("due_date"),
            }, current_user)
        except PlanningError as exc:
            flash(str(exc), "error")
        else:
            flash("Goal created.", "success")
        return redirect(url_for("planning.goals"))
    scope = accessible_project_ids(workspace, current_user, getattr(g, "membership", None))
    query = Goal.query.filter(Goal.workspace_id == workspace.id)
    if scope is not None:
        query = query.filter(db.or_(Goal.project_id.is_(None), Goal.project_id.in_(scope)) if scope else Goal.project_id.is_(None))
    goal_list = query.order_by(Goal.status.asc(), Goal.due_date.asc().nullslast()).all()
    projects_query = Project.query.filter(Project.workspace_id == workspace.id, Project.status != "archived")
    if scope is not None:
        projects_query = projects_query.filter(Project.id.in_(scope)) if scope else projects_query.filter(db.false())
    return render_template(
        "planning/goals.html",
        goals=goal_list,
        projects=projects_query.order_by(Project.title).all(),
        memberships=workspace.memberships,
    )


@planning_bp.route("/goals/<int:goal_id>/update", methods=["POST"])
@login_required
def goal_update(goal_id):
    workspace, _ = require_workspace()
    goal = Goal.query.filter_by(id=goal_id, workspace_id=workspace.id).first_or_404()
    if not has_permission("goal.manage"):
        abort(403)
    if goal.project and not can_manage_project(goal.project):
        abort(403)
    try:
        update_goal(goal, {
            "title": request.form.get("title", goal.title),
            "description": request.form.get("description", goal.description),
            "owner_id": request.form.get("owner_id", goal.owner_id),
            "target_value": request.form.get("target_value"),
            "current_value": request.form.get("current_value"),
            "unit": request.form.get("unit", goal.unit),
            "due_date": request.form.get("due_date"),
            "status": request.form.get("status", goal.status),
        }, current_user)
    except PlanningError as exc:
        flash(str(exc), "error")
    else:
        flash("Goal updated.", "success")
    return redirect(url_for("planning.goals"))


@planning_bp.route("/goals/<int:goal_id>/delete", methods=["POST"])
@login_required
def goal_delete(goal_id):
    workspace, _ = require_workspace()
    goal = Goal.query.filter_by(id=goal_id, workspace_id=workspace.id).first_or_404()
    if not has_permission("goal.manage"):
        abort(403)
    if goal.project and not can_manage_project(goal.project):
        abort(403)
    delete_goal(goal, current_user)
    flash("Goal deleted.", "success")
    return redirect(url_for("planning.goals"))


# ---------------------------------------------------------------- sprint routes

@planning_bp.route("/projects/<int:project_id>/backlog")
@login_required
def backlog(project_id):
    project = _project(project_id)
    workspace = project.workspace
    backlog_tasks = (
        query_tasks(workspace.id, {"project_id": project.id, "backlog": "1", "sort_by": "position", "order": "asc"})
        .all()
    )
    sprints = sorted(project.sprints, key=lambda s: (s.status != "active", s.start_date or utcnow().date()))
    selected_id = to_int(request.args.get("sprint"))
    selected = next((s for s in sprints if s.id == selected_id), None)
    if selected is None and sprints:
        selected = next((s for s in sprints if s.status == "active"), sprints[0])
    selected_tasks = []
    if selected:
        selected_tasks = (
            query_tasks(workspace.id, {"project_id": project.id, "sprint_id": selected.id, "sort_by": "position", "order": "asc"})
            .all()
        )
    return render_template(
        "projects/backlog.html",
        project=project,
        backlog_tasks=backlog_tasks,
        sprints=sprints,
        selected_sprint=selected,
        selected_tasks=selected_tasks,
        can_manage=can_manage_project(project),
    )


@planning_bp.route("/projects/<int:project_id>/sprints", methods=["POST"])
@login_required
@permission_required("sprint.manage")
def sprint_create(project_id):
    project = _project(project_id, write=True)
    _require_manager(project)
    try:
        create_sprint(project, {
            "name": request.form.get("name"),
            "goal": request.form.get("goal"),
            "start_date": request.form.get("start_date"),
            "end_date": request.form.get("end_date"),
        }, current_user)
    except PlanningError as exc:
        flash(str(exc), "error")
    else:
        flash("Sprint created.", "success")
    return redirect(url_for("planning.backlog", project_id=project.id))


@planning_bp.route("/sprints/<int:sprint_id>/update", methods=["POST"])
@login_required
@permission_required("sprint.manage")
def sprint_update(sprint_id):
    workspace, _ = require_workspace()
    sprint = Sprint.query.filter_by(id=sprint_id, workspace_id=workspace.id).first_or_404()
    _require_manager(sprint.project)
    if sprint.status == "completed":
        flash("Completed sprints cannot be edited.", "error")
        return redirect(url_for("planning.backlog", project_id=sprint.project_id))
    try:
        update_sprint(sprint, {
            "name": request.form.get("name", sprint.name),
            "goal": request.form.get("goal", sprint.goal),
            "start_date": request.form.get("start_date"),
            "end_date": request.form.get("end_date"),
        }, current_user)
    except PlanningError as exc:
        flash(str(exc), "error")
    else:
        flash("Sprint updated.", "success")
    return redirect(url_for("planning.backlog", project_id=sprint.project_id, sprint=sprint.id))


@planning_bp.route("/sprints/<int:sprint_id>/start", methods=["POST"])
@login_required
@permission_required("sprint.manage")
def sprint_start(sprint_id):
    workspace, _ = require_workspace()
    sprint = Sprint.query.filter_by(id=sprint_id, workspace_id=workspace.id).first_or_404()
    _require_manager(sprint.project)
    try:
        start_sprint(sprint, current_user)
    except PlanningError as exc:
        flash(str(exc), "error")
    else:
        flash(f"Sprint '{sprint.name}' started.", "success")
    return redirect(url_for("planning.backlog", project_id=sprint.project_id, sprint=sprint.id))


@planning_bp.route("/sprints/<int:sprint_id>/complete", methods=["POST"])
@login_required
@permission_required("sprint.manage")
def sprint_complete(sprint_id):
    workspace, _ = require_workspace()
    sprint = Sprint.query.filter_by(id=sprint_id, workspace_id=workspace.id).first_or_404()
    _require_manager(sprint.project)
    try:
        complete_sprint(sprint, current_user, move_incomplete=True)
    except PlanningError as exc:
        flash(str(exc), "error")
    else:
        flash(f"Sprint '{sprint.name}' completed. Open tasks moved to the backlog.", "success")
    return redirect(url_for("planning.sprint_report", sprint_id=sprint.id))


@planning_bp.route("/sprints/<int:sprint_id>/delete", methods=["POST"])
@login_required
@permission_required("sprint.manage")
def sprint_delete(sprint_id):
    workspace, _ = require_workspace()
    sprint = Sprint.query.filter_by(id=sprint_id, workspace_id=workspace.id).first_or_404()
    _require_manager(sprint.project)
    if sprint.status == "completed":
        flash("Completed sprints are kept for reporting.", "error")
        return redirect(url_for("planning.backlog", project_id=sprint.project_id))
    project_id = sprint.project_id
    delete_sprint(sprint, current_user)
    flash("Sprint deleted. Its tasks returned to the backlog.", "success")
    return redirect(url_for("planning.backlog", project_id=project_id))


@planning_bp.route("/tasks/<int:task_id>/sprint", methods=["POST"])
@login_required
def assign_sprint(task_id):
    workspace, _ = require_workspace()
    task = Task.query.filter_by(id=task_id, workspace_id=workspace.id).first_or_404()
    if not can_access_project(task.project, write=True):
        abort(403)
    sprint_id = to_int(request.form.get("sprint_id"))
    if sprint_id:
        sprint = Sprint.query.filter_by(id=sprint_id, project_id=task.project_id, workspace_id=workspace.id).first()
        if sprint is None:
            flash("Sprint not found in this project.", "error")
            return redirect(request.referrer or url_for("planning.backlog", project_id=task.project_id))
        if sprint.status == "completed":
            flash("Cannot add tasks to a completed sprint.", "error")
            return redirect(url_for("planning.backlog", project_id=task.project_id))
        task.sprint_id = sprint.id
    else:
        task.sprint_id = None
    db.session.commit()
    if request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.is_json:
        return jsonify({"data": {"task_id": task.id, "sprint_id": task.sprint_id}})
    return redirect(request.referrer or url_for("planning.backlog", project_id=task.project_id))


@planning_bp.route("/sprints/<int:sprint_id>/report")
@login_required
def sprint_report(sprint_id):
    workspace, _ = require_workspace()
    sprint = Sprint.query.filter_by(id=sprint_id, workspace_id=workspace.id).first_or_404()
    if not can_access_project(sprint.project):
        abort(403)
    report = sprint_report(sprint)
    return render_template("planning/sprint_report.html", sprint=sprint, project=sprint.project, **report)
