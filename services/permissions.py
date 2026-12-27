"""Centralized authorization for workspace, project and task actions.

Every route and API endpoint calls these helpers. Templates only hide controls;
the backend always enforces the same rules.
"""

from functools import wraps

from flask import abort, g, jsonify, redirect, request, url_for
from flask_login import current_user

ROLE_ORDER = {
    "guest": 0,
    "member": 1,
    "team_lead": 2,
    "project_manager": 3,
    "admin": 4,
    "owner": 5,
}

ALL_PERMISSIONS = {
    "workspace.view",
    "workspace.edit",
    "workspace.delete",
    "workspace.members.manage",
    "workspace.invite",
    "workspace.teams.manage",
    "workspace.workflows.manage",
    "workspace.settings.manage",
    "workspace.audit.view",
    "workspace.labels.manage",
    "workspace.templates.manage",
    "project.create",
    "project.edit",
    "project.delete",
    "project.archive",
    "project.members.manage",
    "project.settings.manage",
    "document.manage",
    "milestone.manage",
    "goal.manage",
    "sprint.manage",
    "task.create",
    "task.edit",
    "task.delete",
    "task.transition",
    "task.comment",
    "task.watch",
    "task.assign",
    "task.dependency.manage",
    "task.template.manage",
    "time.log",
    "time.edit_others",
    "report.view",
    "attachment.upload",
    "attachment.delete",
    "view.share",
    "ai.use",
    "api.access",
}

ROLE_PERMISSIONS = {
    "owner": set(ALL_PERMISSIONS),
    "admin": set(ALL_PERMISSIONS) - {"workspace.delete"},
    "project_manager": {
        "workspace.view",
        "project.create",
        "project.edit",
        "project.archive",
        "project.members.manage",
        "project.settings.manage",
        "document.manage",
        "milestone.manage",
        "goal.manage",
        "sprint.manage",
        "task.create",
        "task.edit",
        "task.delete",
        "task.transition",
        "task.comment",
        "task.watch",
        "task.assign",
        "task.dependency.manage",
        "task.template.manage",
        "time.log",
        "time.edit_others",
        "report.view",
        "attachment.upload",
        "attachment.delete",
        "view.share",
        "ai.use",
        "api.access",
        "workspace.labels.manage",
    },
    "team_lead": {
        "workspace.view",
        "project.edit",
        "project.members.manage",
        "project.settings.manage",
        "document.manage",
        "milestone.manage",
        "goal.manage",
        "sprint.manage",
        "task.create",
        "task.edit",
        "task.delete",
        "task.transition",
        "task.comment",
        "task.watch",
        "task.assign",
        "task.dependency.manage",
        "task.template.manage",
        "time.log",
        "report.view",
        "attachment.upload",
        "attachment.delete",
        "view.share",
        "ai.use",
        "api.access",
    },
    "member": {
        "workspace.view",
        "task.create",
        "task.edit",
        "task.transition",
        "task.comment",
        "task.watch",
        "task.assign",
        "task.dependency.manage",
        "time.log",
        "report.view",
        "attachment.upload",
        "attachment.delete",
        "ai.use",
        "api.access",
    },
    "guest": {"workspace.view", "report.view", "api.access"},
}


def role_has_permission(role, permission):
    return permission in ROLE_PERMISSIONS.get(role, set())


def has_permission(permission, workspace=None, user=None, membership=None):
    user = user or current_user
    if not getattr(user, "is_authenticated", False):
        return False
    if workspace is None:
        workspace = getattr(g, "workspace", None)
    if workspace is None:
        return False
    if membership is None:
        membership = getattr(g, "membership", None)
        if membership is None or membership.workspace_id != workspace.id:
            membership = workspace.membership_for(user.id)
    if membership is None:
        return False
    return role_has_permission(membership.role, permission)


def is_workspace_admin(role):
    return role in ("owner", "admin")


def can_access_project(project, user=None, membership=None, write=False):
    user = user or current_user
    if not getattr(user, "is_authenticated", False):
        return False
    workspace = project.workspace
    membership = membership or workspace.membership_for(user.id)
    if membership is None:
        return False
    role = membership.role
    if is_workspace_admin(role):
        return True
    project_member = project.member_for(user.id)
    if project.is_private and project_member is None:
        return False
    if not write:
        return True
    if role == "guest":
        return False
    if role in ("project_manager", "team_lead"):
        return True
    return project_member is not None and project_member.role in ("manager", "member")


def can_manage_project(project, user=None, membership=None):
    user = user or current_user
    membership = membership or project.workspace.membership_for(user.id)
    if membership is None:
        return False
    if is_workspace_admin(membership.role):
        return True
    if membership.role in ("project_manager", "team_lead"):
        return True
    project_member = project.member_for(user.id)
    return project_member is not None and project_member.role == "manager"


def can_edit_task(task, user=None, membership=None):
    user = user or current_user
    if not can_access_project(task.project, user, membership, write=True):
        return False
    role = membership.role if membership else task.project.workspace.membership_for(user.id).role
    if role in ("owner", "admin", "project_manager", "team_lead"):
        return True
    if task.created_by == user.id:
        return True
    if task.assigned_to == user.id:
        return True
    if any(a.id == user.id for a in task.assignees):
        return True
    project_member = task.project.member_for(user.id)
    return project_member is not None and project_member.role in ("manager", "member")


def can_transition_task(task, user=None, membership=None):
    user = user or current_user
    if not can_access_project(task.project, user, membership, write=True):
        return False
    role = (membership or task.project.workspace.membership_for(user.id)).role
    if role in ("owner", "admin", "project_manager", "team_lead"):
        return True
    return task.assignee_id_matches(user) if hasattr(task, "assignee_id_matches") else (
        task.assigned_to == user.id or any(a.id == user.id for a in task.assignees) or task.created_by == user.id
    )


def can_delete_task(task, user=None, membership=None):
    user = user or current_user
    if not can_access_project(task.project, user, membership, write=True):
        return False
    role = (membership or task.project.workspace.membership_for(user.id)).role
    if role in ("owner", "admin", "project_manager", "team_lead"):
        return True
    return task.created_by == user.id


def can_edit_comment(comment, user=None, membership=None):
    user = user or current_user
    if comment.author_id == user.id:
        return True
    project = comment.task.project
    membership = membership or project.workspace.membership_for(user.id)
    return membership is not None and membership.role in ("owner", "admin", "project_manager", "team_lead")


def can_log_time_for(user_id, workspace, membership=None):
    if user_id == current_user.id:
        return has_permission("time.log", workspace=workspace, membership=membership)
    return has_permission("time.edit_others", workspace=workspace, membership=membership)


def require_workspace():
    workspace = getattr(g, "workspace", None)
    membership = getattr(g, "membership", None)
    if workspace is None or membership is None:
        abort(403)
    return workspace, membership


def permission_required(permission):
    """Page route decorator. Returns 403 when the role lacks the permission."""

    def wrapper(fn):
        @wraps(fn)
        def decorated(*args, **kwargs):
            if not current_user.is_authenticated:
                return redirect(url_for("auth.login", next=request.full_path))
            workspace = getattr(g, "workspace", None)
            if workspace is None:
                return redirect(url_for("onboarding.index"))
            if not has_permission(permission, workspace=workspace):
                abort(403)
            return fn(*args, **kwargs)

        return decorated

    return wrapper


def api_permission_required(permission):
    def wrapper(fn):
        @wraps(fn)
        def decorated(*args, **kwargs):
            if not current_user.is_authenticated:
                return jsonify({"error": {"code": "unauthenticated", "message": "Authentication required."}}), 401
            workspace = getattr(g, "workspace", None)
            if workspace is None:
                return jsonify({"error": {"code": "no_workspace", "message": "No workspace selected."}}), 400
            if not has_permission(permission, workspace=workspace):
                return jsonify({"error": {"code": "forbidden", "message": "Permission denied."}}), 403
            return fn(*args, **kwargs)

        return decorated

    return wrapper
