from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from database import db
from models.governance import AuditLog
from models.workspace import ROLE_LABELS
from services.permissions import (
    ALL_PERMISSIONS,
    ROLE_PERMISSIONS,
    permission_required,
    require_workspace,
)
from services.workflow_service import (
    add_status,
    delete_status,
    set_transitions,
    update_status,
    workspace_statuses,
)
from utils.parsing import to_int, valid_color

admin_bp = Blueprint("admin", __name__)


@admin_bp.route("/admin")
@login_required
def admin_redirect():
    return redirect(url_for("admin.permissions"))


@admin_bp.route("/admin/permissions")
@login_required
@permission_required("workspace.members.manage")
def permissions():
    workspace, _ = require_workspace()
    matrix = []
    for permission in sorted(ALL_PERMISSIONS):
        roles = [role for role in ("owner", "admin", "project_manager", "team_lead", "member", "guest")
                 if permission in ROLE_PERMISSIONS.get(role, set())]
        matrix.append({"permission": permission, "roles": roles})
    return render_template("admin/permissions.html", matrix=matrix, role_labels=ROLE_LABELS)


@admin_bp.route("/admin/workflows", methods=["GET", "POST"])
@login_required
@permission_required("workspace.workflows.manage")
def workflows():
    workspace, _ = require_workspace()
    if request.method == "POST":
        action = request.form.get("action", "")
        try:
            if action == "add":
                add_status(
                    workspace,
                    request.form.get("key", ""),
                    request.form.get("name", ""),
                    request.form.get("category", "todo"),
                    valid_color(request.form.get("color"), "#5b7fa6"),
                )
                db.session.commit()
                flash("Status added.", "success")
            elif action == "update":
                status = next((s for s in workspace_statuses(workspace.id) if s.id == to_int(request.form.get("status_id"))), None)
                if status is None:
                    flash("Status not found.", "error")
                else:
                    update_status(status, {
                        "name": request.form.get("name"),
                        "category": request.form.get("category"),
                        "color": request.form.get("color"),
                        "position": request.form.get("position"),
                    })
                    db.session.commit()
                    flash("Status updated.", "success")
            elif action == "delete":
                status = next((s for s in workspace_statuses(workspace.id) if s.id == to_int(request.form.get("status_id"))), None)
                if status is None:
                    flash("Status not found.", "error")
                else:
                    delete_status(workspace, status)
                    db.session.commit()
                    flash("Status deleted.", "success")
            elif action == "transitions":
                statuses = workspace_statuses(workspace.id)
                pairs = []
                for source in statuses:
                    for target in statuses:
                        if request.form.get(f"t_{source.id}_{target.id}"):
                            pairs.append((source.key, target.key))
                set_transitions(workspace, pairs)
                db.session.commit()
                flash("Workflow transitions saved.", "success")
        except ValueError as exc:
            db.session.rollback()
            flash(str(exc), "error")
        return redirect(url_for("admin.workflows"))
    statuses = workspace_statuses(workspace.id)
    from models.task import WorkflowTransition

    transitions = {
        (t.from_status_id, t.to_status_id)
        for t in WorkflowTransition.query.filter_by(workspace_id=workspace.id).all()
    }
    return render_template("admin/workflows.html", statuses=statuses, transitions=transitions)


@admin_bp.route("/admin/audit-logs")
@login_required
@permission_required("workspace.audit.view")
def audit_logs():
    workspace, _ = require_workspace()
    page = max(1, request.args.get("page", 1, type=int))
    query = AuditLog.query.filter(
        db.or_(AuditLog.workspace_id == workspace.id, AuditLog.workspace_id.is_(None))
    )
    entity_type = request.args.get("entity_type", "").strip()
    if entity_type:
        query = query.filter(AuditLog.entity_type == entity_type)
    action = request.args.get("action", "").strip()
    if action:
        query = query.filter(AuditLog.action.ilike(f"%{action}%"))
    pagination = query.order_by(AuditLog.created_at.desc()).paginate(page=page, per_page=50, error_out=False)
    return render_template("admin/audit_logs.html", pagination=pagination, entity_type=entity_type, action=action)
