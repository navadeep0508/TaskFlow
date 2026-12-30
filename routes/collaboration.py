import os

from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from sqlalchemy import func

from database import db
from models.agile import Favorite, SavedView
from models.base import utcnow
from models.governance import Notification
from models.project import Project, ProjectMember
from models.task import Task, TaskAttachment, Label
from models.user import User
from services.audit import log_activity, log_audit
from services.permissions import can_access_project, can_manage_project, has_permission, require_workspace
from services.project_service import accessible_project_ids
from services.search_service import search_workspace
from services.task_service import query_tasks
from utils.parsing import json_dump, json_load, to_int
from utils.security import delete_upload, safe_join_upload, save_upload

collab_bp = Blueprint("collab", __name__)


def wants_json():
    return request.is_json or request.headers.get("X-Requested-With") == "XMLHttpRequest"


# ---------------------------------------------------------------- notifications

@collab_bp.route("/notifications")
@login_required
def notifications():
    workspace, _ = require_workspace()
    show = request.args.get("filter", "all")
    query = Notification.query.filter_by(user_id=current_user.id)
    if show == "unread":
        query = query.filter_by(is_read=False)
    page = max(1, request.args.get("page", 1, type=int))
    pagination = query.order_by(Notification.created_at.desc()).paginate(page=page, per_page=30, error_out=False)
    if request.args.get("format") == "json":
        return jsonify({
            "data": [
                {"id": n.id, "title": n.title, "message": n.message, "category": n.category,
                 "url": n.url, "is_read": n.is_read, "created_at": n.created_at.isoformat()}
                for n in pagination.items
            ],
            "meta": {"unread": Notification.query.filter_by(user_id=current_user.id, is_read=False).count()},
        })
    return render_template("notifications/index.html", pagination=pagination, show=show)


@collab_bp.route("/notifications/unread-count")
@login_required
def unread_count():
    count = Notification.query.filter_by(user_id=current_user.id, is_read=False).count()
    return jsonify({"data": {"unread": count}})


@collab_bp.route("/notifications/<int:notification_id>/read", methods=["POST"])
@login_required
def notification_read(notification_id):
    notification = Notification.query.filter_by(id=notification_id, user_id=current_user.id).first_or_404()
    notification.is_read = True
    notification.read_at = utcnow()
    db.session.commit()
    if wants_json():
        return jsonify({"data": {"read": True}})
    target = notification.url if notification.url and notification.url.startswith("/") else url_for("collab.notifications")
    return redirect(target)


@collab_bp.route("/notifications/read-all", methods=["POST"])
@login_required
def notifications_read_all():
    Notification.query.filter_by(user_id=current_user.id, is_read=False).update(
        {"is_read": True, "read_at": utcnow()}
    )
    db.session.commit()
    if wants_json():
        return jsonify({"data": {"read": True}})
    flash("All notifications marked as read.", "success")
    return redirect(url_for("collab.notifications"))


# ---------------------------------------------------------------------- search

@collab_bp.route("/search")
@login_required
def search():
    workspace, membership = require_workspace()
    filters = {
        "q": request.args.get("q", "").strip(),
        "status": request.args.get("status", "").strip(),
        "priority": request.args.get("priority", "").strip(),
        "assignee_id": request.args.get("assignee_id", "").strip(),
        "label_id": request.args.get("label_id", "").strip(),
        "project_id": request.args.get("project_id", "").strip(),
        "due_before": request.args.get("due_before", "").strip(),
        "sort_by": request.args.get("sort_by", "updated_at"),
        "order": request.args.get("order", "desc"),
    }
    results = search_workspace(workspace, current_user, membership, filters)
    saved_views = SavedView.query.filter(
        SavedView.workspace_id == workspace.id,
        db.or_(SavedView.user_id == current_user.id, SavedView.is_shared.is_(True)),
    ).order_by(SavedView.is_favorite.desc(), SavedView.name).all()
    scope = accessible_project_ids(workspace, current_user, membership)
    projects_query = Project.query.filter(Project.workspace_id == workspace.id, Project.status != "archived")
    if scope is not None:
        projects_query = projects_query.filter(Project.id.in_(scope)) if scope else projects_query.filter(db.false())
    return render_template(
        "search/results.html",
        results=results,
        filters=filters,
        saved_views=saved_views,
        projects=projects_query.order_by(Project.title).all(),
        memberships=workspace.memberships,
        labels=Label.query.filter_by(workspace_id=workspace.id).order_by(Label.name).all(),
        query_string=request.query_string.decode("utf-8"),
    )


# -------------------------------------------------------------------- my tasks

@collab_bp.route("/my-tasks")
@login_required
def my_tasks():
    workspace, membership = require_workspace()
    tab = request.args.get("tab", "assigned")
    scope = accessible_project_ids(workspace, current_user, membership)
    base = {"archived": request.args.get("archived", "")}
    if tab == "assigned":
        query = query_tasks(workspace.id, {**base, "assignee_id": current_user.id, "category": "open", "sort_by": "due_date", "order": "asc"}, scope)
    elif tab == "created":
        query = query_tasks(workspace.id, {**base, "created_by": current_user.id, "sort_by": "updated_at", "order": "desc"}, scope)
    elif tab == "watching":
        query = query_tasks(workspace.id, {**base, "watcher_id": current_user.id, "sort_by": "updated_at", "order": "desc"}, scope)
    elif tab == "overdue":
        query = query_tasks(workspace.id, {**base, "overdue": "1", "sort_by": "due_date", "order": "asc"}, scope)
    elif tab == "upcoming":
        query = query_tasks(workspace.id, {**base, "upcoming_days": "7", "sort_by": "due_date", "order": "asc"}, scope)
    elif tab == "archived":
        query = query_tasks(workspace.id, {"archived": "1", "sort_by": "updated_at", "order": "desc"}, scope)
    elif tab == "favorites":
        favorite_ids = [
            row[0] for row in db.session.query(Favorite.entity_id).filter_by(
                user_id=current_user.id, workspace_id=workspace.id, entity_type="task"
            ).all()
        ]
        query = query_tasks(workspace.id, {"archived": "all", "sort_by": "updated_at", "order": "desc"}, scope)
        query = query.filter(Task.id.in_(favorite_ids)) if favorite_ids else query.filter(db.false())
    elif tab == "recent":
        recent_ids = request.args.get("ids", "")
        ids = [int(x) for x in recent_ids.split(",") if x.strip().isdigit()][:30]
        query = query_tasks(workspace.id, {"archived": "all"}, scope)
        query = query.filter(Task.id.in_(ids)) if ids else query.filter(db.false())
    else:
        tab = "assigned"
        query = query_tasks(workspace.id, {**base, "assignee_id": current_user.id, "sort_by": "due_date", "order": "asc"}, scope)
    tasks = query.limit(200).all()
    favorites = {
        row[0] for row in db.session.query(Favorite.entity_id).filter_by(
            user_id=current_user.id, workspace_id=workspace.id, entity_type="task"
        ).all()
    }
    return render_template("my_tasks/index.html", tab=tab, tasks=tasks, favorite_ids=favorites)


@collab_bp.route("/favorites/toggle", methods=["POST"])
@login_required
def toggle_favorite():
    workspace, _ = require_workspace()
    data = request.get_json(silent=True) or request.form
    entity_type = data.get("entity_type", "task")
    entity_id = to_int(data.get("entity_id"))
    if entity_type not in ("task", "project") or not entity_id:
        return jsonify({"error": {"code": "validation_error", "message": "entity_type and entity_id are required."}}), 400
    if entity_type == "task":
        task = Task.query.filter_by(id=entity_id, workspace_id=workspace.id).first()
        if task is None or not can_access_project(task.project):
            abort(403 if task else 404)
    else:
        project = Project.query.filter_by(id=entity_id, workspace_id=workspace.id).first()
        if project is None or not can_access_project(project):
            abort(403 if project else 404)
    existing = Favorite.query.filter_by(
        user_id=current_user.id, workspace_id=workspace.id, entity_type=entity_type, entity_id=entity_id
    ).first()
    if existing:
        db.session.delete(existing)
        active = False
    else:
        db.session.add(Favorite(user_id=current_user.id, workspace_id=workspace.id, entity_type=entity_type, entity_id=entity_id))
        active = True
    db.session.commit()
    if wants_json():
        return jsonify({"data": {"favorite": active}})
    return redirect(request.referrer or url_for("collab.my_tasks"))


# ------------------------------------------------------------------ saved views

@collab_bp.route("/views", methods=["POST"])
@login_required
def create_view():
    workspace, _ = require_workspace()
    name = (request.form.get("name") or "").strip()[:100]
    view_type = request.form.get("view_type", "search")
    if view_type not in ("search", "projects", "my_tasks", "board", "list", "table", "calendar", "timeline", "gantt"):
        view_type = "search"
    if not name:
        flash("Give the view a name.", "error")
        return redirect(request.referrer or url_for("collab.search"))
    filters_text = (request.form.get("filters") or "").strip()[:2000]
    project_id = to_int(request.form.get("project_id"))
    project = None
    if project_id and view_type not in ("search", "projects", "my_tasks"):
        project = Project.query.filter_by(id=project_id, workspace_id=workspace.id).first()
        if project is None or not can_access_project(project):
            abort(403)
    is_shared = request.form.get("is_shared") == "on" and has_permission("view.share")
    if view_type == "my_tasks":
        filters_text = json_dump({"tab": request.form.get("tab", "assigned")})
    elif view_type not in ("search", "projects", "my_tasks"):
        filters_text = json_dump({"query": filters_text})
    else:
        filters_text = json_dump({"query": filters_text})
    view = SavedView(
        workspace_id=workspace.id,
        project_id=project.id if project else None,
        user_id=current_user.id,
        name=name,
        view_type=view_type,
        filters=filters_text,
        is_favorite=request.form.get("is_favorite") == "on",
        is_shared=is_shared,
    )
    db.session.add(view)
    db.session.commit()
    flash("View saved.", "success")
    return redirect(request.referrer or url_for("collab.search"))


def _append_query_string(base_url: str, query_string: str) -> str:
    """Append an existing query string safely without passing user keys to url_for."""
    from urllib.parse import parse_qsl, urlencode

    pairs = [(k, v) for k, v in parse_qsl(query_string, keep_blank_values=True) if v != ""]
    if not pairs:
        return base_url
    sep = "&" if "?" in base_url else "?"
    return f"{base_url}{sep}{urlencode(pairs)}"


@collab_bp.route("/views/<int:view_id>/open")
@login_required
def open_view(view_id):
    from urllib.parse import urlencode

    workspace, _ = require_workspace()
    view = SavedView.query.filter_by(id=view_id, workspace_id=workspace.id).first_or_404()
    if view.user_id != current_user.id and not view.is_shared:
        abort(403)
    payload = json_load(view.filters, {}) or {}
    query = payload.get("query", "")
    if view.view_type == "search":
        base = url_for("collab.search")
        return redirect(f"{base}?{urlencode({'q': query})}" if query else base)
    if view.view_type == "projects":
        base = url_for("project.projects")
        return redirect(f"{base}?{urlencode({'q': query})}" if query else base)
    if view.view_type == "my_tasks":
        return redirect(url_for("collab.my_tasks", tab=payload.get("tab", "assigned")))
    if view.project_id:
        project = db.session.get(Project, view.project_id)
        if project is None or project.workspace_id != workspace.id or not can_access_project(project):
            abort(404)
        base = url_for(f"project.{view.view_type}", project_id=view.project_id)
        return redirect(_append_query_string(base, query) if query else base)
    return redirect(url_for("project.projects"))


@collab_bp.route("/views/<int:view_id>/delete", methods=["POST"])
@login_required
def delete_view(view_id):
    workspace, _ = require_workspace()
    view = SavedView.query.filter_by(id=view_id, workspace_id=workspace.id).first_or_404()
    if view.user_id != current_user.id and not has_permission("workspace.members.manage"):
        abort(403)
    db.session.delete(view)
    db.session.commit()
    flash("View deleted.", "success")
    return redirect(request.referrer or url_for("collab.search"))


# ------------------------------------------------------------------ attachments

def _task_for_upload(task_id):
    workspace, _ = require_workspace()
    task = Task.query.filter_by(id=task_id, workspace_id=workspace.id).first_or_404()
    if not can_access_project(task.project, write=True):
        abort(403)
    return task


@collab_bp.route("/tasks/<int:task_id>/attachments", methods=["POST"])
@login_required
def upload_task_attachment(task_id):
    task = _task_for_upload(task_id)
    if not has_permission("attachment.upload"):
        abort(403)
    try:
        metadata = save_upload(request.files.get("file"), task.workspace_id)
    except ValueError as exc:
        if wants_json():
            return jsonify({"error": {"code": "upload_failed", "message": str(exc)}}), 400
        flash(str(exc), "error")
        return redirect(url_for("project.board", project_id=task.project_id, task=task.id))
    attachment = TaskAttachment(
        task_id=task.id,
        project_id=task.project_id,
        workspace_id=task.workspace_id,
        uploaded_by=current_user.id,
        **metadata,
    )
    db.session.add(attachment)
    log_activity(task.workspace_id, task.project_id, task.id, current_user.id, "attachment.uploaded",
                 f"{current_user.name} attached {metadata['filename']} to {task.identifier}")
    db.session.commit()
    if wants_json():
        return jsonify({"data": {"id": attachment.id, "filename": attachment.filename}}), 201
    flash("Attachment uploaded.", "success")
    return redirect(url_for("project.board", project_id=task.project_id, task=task.id))


@collab_bp.route("/projects/<int:project_id>/documents", methods=["POST"])
@login_required
def upload_project_document(project_id):
    workspace, _ = require_workspace()
    project = Project.query.filter_by(id=project_id, workspace_id=workspace.id).first_or_404()
    if not can_access_project(project, write=True) or not has_permission("attachment.upload"):
        abort(403)
    try:
        metadata = save_upload(request.files.get("file"), workspace.id)
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("project.overview", project_id=project.id))
    attachment = TaskAttachment(
        task_id=None,
        project_id=project.id,
        workspace_id=workspace.id,
        uploaded_by=current_user.id,
        **metadata,
    )
    db.session.add(attachment)
    log_activity(workspace.id, project.id, None, current_user.id, "document.uploaded",
                 f"{current_user.name} uploaded {metadata['filename']} to {project.title}")
    db.session.commit()
    flash("Document uploaded.", "success")
    return redirect(url_for("project.overview", project_id=project.id))


@collab_bp.route("/attachments/<int:attachment_id>")
@login_required
def download_attachment(attachment_id):
    workspace, _ = require_workspace()
    attachment = TaskAttachment.query.filter_by(id=attachment_id, workspace_id=workspace.id).first_or_404()
    task = attachment.task
    project = task.project if task is not None else attachment.project
    if project is None or project.workspace_id != workspace.id or not can_access_project(project):
        abort(403)
    try:
        path = safe_join_upload(attachment.file_path)
    except ValueError:
        abort(404)
    if not os.path.isfile(path):
        abort(404)
    return send_file(
        path,
        as_attachment=True,
        download_name=attachment.filename,
        mimetype=attachment.content_type or "application/octet-stream",
        max_age=0,
    )


@collab_bp.route("/attachments/<int:attachment_id>/delete", methods=["POST"])
@login_required
def delete_attachment(attachment_id):
    workspace, _ = require_workspace()
    attachment = TaskAttachment.query.filter_by(id=attachment_id, workspace_id=workspace.id).first_or_404()
    task = attachment.task
    project = task.project if task is not None else attachment.project
    if project is None or project.workspace_id != workspace.id:
        abort(404)
    if attachment.uploaded_by != current_user.id and not can_manage_project(project):
        abort(403)
    key = attachment.file_path
    task_id = attachment.task_id
    project_id = project.id
    log_audit(workspace.id, current_user.id, "attachment", attachment.id, "attachment.delete", attachment.filename)
    db.session.delete(attachment)
    db.session.commit()
    delete_upload(key)
    flash("Attachment deleted.", "success")
    if task_id:
        return redirect(url_for("project.board", project_id=project_id, task=task_id))
    return redirect(url_for("project.overview", project_id=project_id))
