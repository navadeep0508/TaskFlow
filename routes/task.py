from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from database import db
from models.agile import TimeEntry
from models.project import Project
from models.task import CustomField, Label, Task, TaskTemplate
from services.permissions import (
    can_access_project,
    can_delete_task,
    can_edit_comment,
    can_edit_task,
    can_manage_project,
    can_transition_task,
    has_permission,
    require_workspace,
)
from services.serializers import task_to_dict
from services.task_service import (
    TaskError,
    add_comment,
    add_dependency,
    create_task,
    delete_comment,
    delete_task,
    duplicate_task,
    remove_dependency,
    set_archived,
    transition_task,
    update_comment,
    update_task,
)
from services.workflow_service import can_transition, workspace_statuses
from utils.parsing import clean_text, to_int

task_bp = Blueprint("task", __name__)


def wants_json():
    if request.is_json or request.path.startswith("/api/"):
        return True
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return True
    accept = request.headers.get("Accept", "")
    return "application/json" in accept and "text/html" not in accept


def _get_task(task_id):
    workspace, membership = require_workspace()
    task = Task.query.filter_by(id=task_id, workspace_id=workspace.id).first_or_404()
    if not can_access_project(task.project):
        abort(403)
    return task, membership


def _fields_from_request():
    data = request.get_json(silent=True) if request.is_json else request.form.to_dict()
    if not isinstance(data, dict):
        data = {}
    if not request.is_json:
        for key in ("assignees", "labels", "watchers"):
            if key in request.form:
                data[key] = request.form.getlist(key)
        if request.form.get("assignees") == "":
            data["assignees"] = []
        custom_fields = {}
        for key in request.form:
            if key.startswith("cf_"):
                custom_fields[key[3:]] = request.form.get(key)
        if custom_fields:
            data["custom_fields"] = custom_fields
    return data


@task_bp.route("/tasks")
@login_required
def tasks_index_redirect():
    return redirect(url_for("collab.my_tasks"))


@task_bp.route("/tasks/create", methods=["POST"])
@login_required
def create():
    workspace, membership = require_workspace()
    if not has_permission("task.create"):
        abort(403)
    data = _fields_from_request()
    project_id = to_int(data.get("project_id"))
    project = Project.query.filter_by(id=project_id, workspace_id=workspace.id).first()
    if project is None:
        if wants_json():
            return jsonify({"error": {"code": "not_found", "message": "Project not found."}}), 404
        flash("Choose a valid project.", "error")
        return redirect(request.referrer or url_for("project.projects"))
    if not can_access_project(project, write=True):
        abort(403)

    template_id = to_int(data.get("template_id"))
    if template_id and not data.get("title"):
        template = TaskTemplate.query.filter_by(id=template_id, workspace_id=workspace.id).first()
        if template:
            data.setdefault("title", template.title)
            data.setdefault("description", template.description)
            data.setdefault("priority", template.priority)
            data.setdefault("estimate_hours", template.estimate_hours)
            if template.default_status:
                data.setdefault("status", template.default_status)
    try:
        task = create_task(workspace, project, data, current_user)
    except (TaskError, ValueError) as exc:
        if wants_json():
            return jsonify({"error": {"code": "validation_error", "message": str(exc)}}), 400
        flash(str(exc), "error")
        return redirect(request.referrer or url_for("project.board", project_id=project.id))
    if wants_json():
        return jsonify({"data": task_to_dict(task, detail=True)}), 201
    flash(f"Task {task.identifier} created.", "success")
    next_url = request.form.get("next") or request.referrer
    if next_url and next_url.startswith("/"):
        return redirect(next_url)
    return redirect(url_for("project.board", project_id=project.id, task=task.id))


@task_bp.route("/tasks/<int:task_id>")
@login_required
def detail(task_id):
    task, _ = _get_task(task_id)
    return redirect(url_for("project.board", project_id=task.project_id, task=task.id))


@task_bp.route("/tasks/<int:task_id>/panel")
@login_required
def panel(task_id):
    task, membership = _get_task(task_id)
    workspace = task.workspace
    statuses = workspace_statuses(workspace.id)
    allowed = [s for s in statuses if s.key == task.status or can_transition(task, s.key, statuses)]
    members = [
        m for m in workspace.memberships if m.user is not None and m.user.is_active
    ]
    custom_fields = CustomField.query.filter(
        CustomField.workspace_id == workspace.id,
        db.or_(CustomField.project_id == task.project_id, CustomField.project_id.is_(None)),
    ).order_by(CustomField.position).all()
    return render_template(
        "tasks/panel.html",
        task=task,
        project=task.project,
        statuses=allowed,
        all_statuses=statuses,
        memberships=members,
        labels=Label.query.filter_by(workspace_id=workspace.id).order_by(Label.name).all(),
        custom_fields=custom_fields,
        milestones=task.project.milestones,
        sprints=task.project.sprints,
        goals=task.project.goals,
        can_edit=can_edit_task(task),
        can_delete=can_delete_task(task),
        can_transition=can_transition_task(task),
        running_timer=TimeEntry.query.filter_by(user_id=current_user.id, workspace_id=workspace.id, ended_at=None).first(),
        workspace=workspace,
        membership=membership,
    )


@task_bp.route("/tasks/<int:task_id>/update", methods=["POST"])
@login_required
def update(task_id):
    task, _ = _get_task(task_id)
    if not can_edit_task(task):
        abort(403)
    data = _fields_from_request()
    if "status" in data and not can_transition_task(task):
        data.pop("status", None)
    if "assignees" in data and not has_permission("task.assign"):
        data.pop("assignees", None)
    try:
        update_task(task, data, current_user)
    except (TaskError, ValueError) as exc:
        db.session.rollback()
        if wants_json():
            return jsonify({"error": {"code": "validation_error", "message": str(exc)}}), 400
        flash(str(exc), "error")
        return redirect(url_for("project.board", project_id=task.project_id, task=task.id))
    if wants_json():
        return jsonify({"data": task_to_dict(task, detail=True)})
    flash("Task updated.", "success")
    return redirect(url_for("project.board", project_id=task.project_id, task=task.id))


@task_bp.route("/tasks/<int:task_id>/transition", methods=["POST"])
@login_required
def transition(task_id):
    task, _ = _get_task(task_id)
    if not can_transition_task(task):
        abort(403)
    data = _fields_from_request()
    target_key = clean_text(data.get("status"))
    if not target_key:
        return jsonify({"error": {"code": "validation_error", "message": "status is required."}}), 400
    try:
        spawned = transition_task(task, current_user, target_key)
    except TaskError as exc:
        db.session.rollback()
        return jsonify({"error": {"code": "transition_not_allowed", "message": str(exc)}}), 400
    payload = {"data": task_to_dict(task, detail=True)}
    if spawned is not None:
        payload["meta"] = {"recurring_task": task_to_dict(spawned)}
    return jsonify(payload)


@task_bp.route("/tasks/<int:task_id>/delete", methods=["POST"])
@login_required
def delete(task_id):
    task, _ = _get_task(task_id)
    if not can_delete_task(task):
        abort(403)
    project_id = task.project_id
    delete_task(task, current_user)
    if wants_json():
        return jsonify({"data": {"deleted": True}})
    flash("Task deleted.", "success")
    return redirect(url_for("project.board", project_id=project_id))


@task_bp.route("/tasks/<int:task_id>/archive", methods=["POST"])
@login_required
def archive(task_id):
    task, _ = _get_task(task_id)
    if not can_edit_task(task):
        abort(403)
    set_archived(task, current_user, True)
    if wants_json():
        return jsonify({"data": task_to_dict(task)})
    flash("Task archived.", "success")
    return redirect(request.referrer or url_for("project.board", project_id=task.project_id))


@task_bp.route("/tasks/<int:task_id>/restore", methods=["POST"])
@login_required
def restore(task_id):
    task, _ = _get_task(task_id)
    if not can_edit_task(task):
        abort(403)
    set_archived(task, current_user, False)
    if wants_json():
        return jsonify({"data": task_to_dict(task)})
    flash("Task restored.", "success")
    return redirect(url_for("project.board", project_id=task.project_id))


@task_bp.route("/tasks/<int:task_id>/duplicate", methods=["POST"])
@login_required
def duplicate(task_id):
    task, _ = _get_task(task_id)
    if not has_permission("task.create") or not can_access_project(task.project, write=True):
        abort(403)
    copy = duplicate_task(task, current_user)
    if wants_json():
        return jsonify({"data": task_to_dict(copy)}), 201
    flash(f"Task duplicated as {copy.identifier}.", "success")
    return redirect(url_for("project.board", project_id=task.project_id, task=copy.id))


@task_bp.route("/tasks/<int:task_id>/dependencies", methods=["POST"])
@login_required
def dependency_add(task_id):
    task, _ = _get_task(task_id)
    if not can_edit_task(task) or not has_permission("task.dependency.manage"):
        abort(403)
    data = _fields_from_request()
    depends_on_id = to_int(data.get("depends_on_id"))
    if not depends_on_id:
        if wants_json():
            return jsonify({"error": {"code": "validation_error", "message": "depends_on_id is required."}}), 400
        flash("Choose a task to depend on.", "error")
        return redirect(url_for("project.board", project_id=task.project_id, task=task.id))
    dependency = Task.query.filter_by(id=depends_on_id, workspace_id=task.workspace_id).first()
    if dependency is None:
        if wants_json():
            return jsonify({"error": {"code": "not_found", "message": "Task not found in this workspace."}}), 404
        flash("Task not found in this workspace.", "error")
        return redirect(url_for("project.board", project_id=task.project_id, task=task.id))
    try:
        add_dependency(task, dependency, current_user)
    except TaskError as exc:
        db.session.rollback()
        if wants_json():
            return jsonify({"error": {"code": "validation_error", "message": str(exc)}}), 400
        flash(str(exc), "error")
        return redirect(url_for("project.board", project_id=task.project_id, task=task.id))
    db.session.commit()
    if wants_json():
        return jsonify({"data": task_to_dict(task, detail=True)}), 201
    flash("Dependency added.", "success")
    return redirect(url_for("project.board", project_id=task.project_id, task=task.id))


@task_bp.route("/tasks/<int:task_id>/dependencies/<int:dep_id>/remove", methods=["POST"])
@login_required
def dependency_remove(task_id, dep_id):
    task, _ = _get_task(task_id)
    if not can_edit_task(task):
        abort(403)
    remove_dependency(task, dep_id, current_user)
    db.session.commit()
    if wants_json():
        return jsonify({"data": task_to_dict(task, detail=True)})
    flash("Dependency removed.", "success")
    return redirect(url_for("project.board", project_id=task.project_id, task=task.id))


@task_bp.route("/tasks/<int:task_id>/comments", methods=["POST"])
@login_required
def comment_create(task_id):
    task, _ = _get_task(task_id)
    if not has_permission("task.comment") or not can_access_project(task.project, write=True):
        abort(403)
    data = _fields_from_request()
    try:
        add_comment(task, current_user, data.get("body", ""))
    except TaskError as exc:
        if wants_json():
            return jsonify({"error": {"code": "validation_error", "message": str(exc)}}), 400
        flash(str(exc), "error")
        return redirect(url_for("project.board", project_id=task.project_id, task=task.id))
    if wants_json():
        return jsonify({"data": task_to_dict(task, detail=True)}), 201
    return redirect(url_for("project.board", project_id=task.project_id, task=task.id))


@task_bp.route("/comments/<int:comment_id>/update", methods=["POST"])
@login_required
def comment_update(comment_id):
    from models.task import TaskComment

    comment = db.session.get(TaskComment, comment_id)
    if comment is None:
        abort(404)
    task = comment.task
    _get_task(task.id)
    if not can_edit_comment(comment):
        abort(403)
    data = _fields_from_request()
    try:
        update_comment(comment, current_user, data.get("body", ""))
        db.session.commit()
    except TaskError as exc:
        db.session.rollback()
        if wants_json():
            return jsonify({"error": {"code": "validation_error", "message": str(exc)}}), 400
        flash(str(exc), "error")
    return redirect(url_for("project.board", project_id=task.project_id, task=task.id))


@task_bp.route("/comments/<int:comment_id>/delete", methods=["POST"])
@login_required
def comment_delete(comment_id):
    from models.task import TaskComment

    comment = db.session.get(TaskComment, comment_id)
    if comment is None:
        abort(404)
    task = comment.task
    _get_task(task.id)
    if not can_edit_comment(comment):
        abort(403)
    delete_comment(comment, current_user)
    db.session.commit()
    if wants_json():
        return jsonify({"data": {"deleted": True}})
    return redirect(url_for("project.board", project_id=task.project_id, task=task.id))


@task_bp.route("/tasks/<int:task_id>/watch", methods=["POST"])
@login_required
def watch(task_id):
    task, _ = _get_task(task_id)
    if not has_permission("task.watch"):
        abort(403)
    if current_user in task.watchers:
        task.watchers.remove(current_user)
        watching = False
    else:
        task.watchers.append(current_user)
        watching = True
    db.session.commit()
    if wants_json():
        return jsonify({"data": {"watching": watching}})
    flash("Watching this task." if watching else "Stopped watching this task.", "success")
    return redirect(url_for("project.board", project_id=task.project_id, task=task.id))


@task_bp.route("/task-templates", methods=["POST"])
@login_required
def save_task_template():
    workspace, _ = require_workspace()
    if not has_permission("task.template.manage"):
        abort(403)
    task_id = to_int(request.form.get("task_id"))
    name = clean_text(request.form.get("name"), 120)
    task = Task.query.filter_by(id=task_id, workspace_id=workspace.id).first() if task_id else None
    if task is None or not name:
        flash("Choose a task and template name.", "error")
        return redirect(request.referrer or url_for("dashboard"))
    template = TaskTemplate(
        workspace_id=workspace.id,
        name=name,
        title=clean_text(request.form.get("title"), 200) or task.title,
        description=task.description,
        priority=task.priority,
        estimate_hours=task.estimate_hours,
        default_status=task.status,
        created_by=current_user.id,
    )
    db.session.add(template)
    db.session.commit()
    flash("Task template saved.", "success")
    return redirect(request.referrer or url_for("dashboard"))
