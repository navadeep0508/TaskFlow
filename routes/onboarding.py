from datetime import datetime

from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required

from database import db
from models.base import utcnow
from models.workspace import Invitation, WorkspaceMembership
from services.invitation_service import InvitationError, accept_invitation, find_invitation
from services.workspace_service import WorkspaceError, create_workspace

onboarding_bp = Blueprint("onboarding", __name__)


def _pending_invitations(email):
    return [
        invitation for invitation in Invitation.query.filter(
            db.func.lower(Invitation.email) == email.lower()
        ).order_by(Invitation.created_at.desc()).all()
        if invitation.is_valid
    ]


@onboarding_bp.route("/onboarding")
@login_required
def index():
    memberships = WorkspaceMembership.query.filter_by(user_id=current_user.id).all()
    workspaces = [m.workspace for m in memberships if m.workspace]
    return render_template(
        "onboarding/index.html",
        user_workspaces=workspaces,
        pending_invitations=_pending_invitations(current_user.email),
    )


@onboarding_bp.route("/onboarding", methods=["POST"])
@login_required
def create():
    name = request.form.get("name", "")
    description = request.form.get("description", "")
    color = request.form.get("color")
    try:
        workspace = create_workspace(current_user, name, description, color)
    except WorkspaceError as exc:
        flash(str(exc), "error")
        return redirect(url_for("onboarding.index"))
    session["workspace_id"] = workspace.id
    flash(f"Workspace '{workspace.name}' created. Add your first project to get started.", "success")
    return redirect(url_for("dashboard"))


@onboarding_bp.route("/invitations/<token>", methods=["GET", "POST"])
def accept_invitation_page(token):
    invitation = find_invitation(token)
    if invitation is None:
        flash("This invitation is invalid, used or expired.", "error")
        return redirect(url_for("auth.login") if not current_user.is_authenticated else url_for("dashboard"))
    if not current_user.is_authenticated:
        return redirect(url_for("auth.login", next=url_for("onboarding.accept_invitation", token=token)))
    if current_user.email.lower() != invitation.email.lower():
        flash("This invitation was sent to a different email address.", "error")
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        try:
            workspace_id = accept_invitation(invitation, current_user)
        except InvitationError as exc:
            flash(str(exc), "error")
            return redirect(url_for("onboarding.index"))
        session["workspace_id"] = workspace_id
        flash(f"You joined {invitation.workspace.name}.", "success")
        return redirect(url_for("dashboard"))
    return render_template("onboarding/invitation.html", invitation=invitation, token=token)
