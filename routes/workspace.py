from flask import Blueprint, abort, flash, g, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required
from sqlalchemy import func

from database import db
from models.governance import ActivityEvent
from models.project import Project, ProjectTemplate
from models.task import Label
from models.user import User
from models.workspace import Invitation, ROLE_LABELS, Team, TeamMembership, Workspace, WorkspaceMembership
from services.audit import log_audit
from services.invitation_service import InvitationError, create_invitation, revoke_invitation
from services.permissions import permission_required, require_workspace
from services.workspace_service import (
    ASSIGNABLE_ROLES,
    WorkspaceError,
    add_member,
    add_team_member,
    change_member_role,
    create_team,
    delete_team,
    remove_member,
    remove_team_member,
    update_team,
    update_workspace,
)
from utils.parsing import to_int, valid_color

workspace_bp = Blueprint("workspace", __name__)


@workspace_bp.route("/workspaces/<int:workspace_id>/switch", methods=["POST"])
@login_required
def switch_workspace(workspace_id):
    membership = WorkspaceMembership.query.filter_by(user_id=current_user.id, workspace_id=workspace_id).first()
    if membership is None:
        abort(403)
    session["workspace_id"] = workspace_id
    target = request.form.get("next") or ""
    if target.startswith("/") and not target.startswith("//"):
        return redirect(target)
    return redirect(url_for("dashboard"))


@workspace_bp.route("/settings")
@login_required
def settings_redirect():
    return redirect(url_for("workspace.settings"))


@workspace_bp.route("/workspace/settings", methods=["GET", "POST"])
@login_required
@permission_required("workspace.settings.manage")
def settings():
    workspace, membership = require_workspace()
    if request.method == "POST":
        data = {
            "name": request.form.get("name"),
            "description": request.form.get("description"),
            "color": request.form.get("color"),
            "capacity_hours": request.form.get("capacity_hours"),
            "timezone": request.form.get("timezone"),
            "week_start": request.form.get("week_start"),
        }
        if "name" not in request.form or not request.form.get("name"):
            data.pop("name", None)
        try:
            update_workspace(workspace, data, current_user)
        except WorkspaceError as exc:
            flash(str(exc), "error")
        else:
            flash("Workspace settings saved.", "success")
        return redirect(url_for("workspace.settings"))

    labels = Label.query.filter_by(workspace_id=workspace.id).order_by(Label.name).all()
    templates = ProjectTemplate.query.filter(
        db.or_(ProjectTemplate.workspace_id == workspace.id, ProjectTemplate.workspace_id.is_(None))
    ).order_by(ProjectTemplate.name).all()
    return render_template(
        "workspace/settings.html",
        labels=labels,
        templates=templates,
        role_labels=ROLE_LABELS,
        week_days=["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
    )


@workspace_bp.route("/workspace/members")
@login_required
def members():
    workspace, membership = require_workspace()
    memberships = (
        WorkspaceMembership.query.filter_by(workspace_id=workspace.id)
        .join(WorkspaceMembership.user)
        .order_by(User.name)
        .all()
    )
    invitations = (
        Invitation.query.filter_by(workspace_id=workspace.id)
        .order_by(Invitation.created_at.desc())
        .limit(50)
        .all()
    )
    teams = Team.query.filter_by(workspace_id=workspace.id).order_by(Team.name).all()
    invite_link = session.pop("invite_link", None)
    return render_template(
        "workspace/members.html",
        memberships=memberships,
        invitations=invitations,
        teams=teams,
        role_labels=ROLE_LABELS,
        assignable_roles=ASSIGNABLE_ROLES,
        invite_link=invite_link,
    )


@workspace_bp.route("/workspace/members/invite", methods=["POST"])
@login_required
@permission_required("workspace.invite")
def invite_member():
    workspace, _ = require_workspace()
    try:
        invitation, link = create_invitation(
            workspace,
            request.form.get("email", ""),
            request.form.get("role", "member"),
            current_user,
            team_id=to_int(request.form.get("team_id")),
        )
    except InvitationError as exc:
        flash(str(exc), "error")
        return redirect(url_for("workspace.members"))
    session["invite_link"] = link
    flash(f"Invitation created for {invitation.email}. It expires in 7 days.", "success")
    return redirect(url_for("workspace.members"))


@workspace_bp.route("/workspace/invitations/<int:invitation_id>/revoke", methods=["POST"])
@login_required
@permission_required("workspace.invite")
def revoke_invite(invitation_id):
    workspace, _ = require_workspace()
    invitation = Invitation.query.filter_by(id=invitation_id, workspace_id=workspace.id).first_or_404()
    if invitation.accepted_at or invitation.revoked_at:
        flash("This invitation is no longer active.", "error")
    else:
        revoke_invitation(invitation, current_user)
        flash("Invitation revoked.", "success")
    return redirect(url_for("workspace.members"))


@workspace_bp.route("/workspace/members/<int:user_id>/role", methods=["POST"])
@login_required
@permission_required("workspace.members.manage")
def change_role(user_id):
    workspace, _ = require_workspace()
    membership = WorkspaceMembership.query.filter_by(workspace_id=workspace.id, user_id=user_id).first_or_404()
    try:
        change_member_role(workspace, membership, request.form.get("role", ""), current_user)
    except WorkspaceError as exc:
        flash(str(exc), "error")
    else:
        flash("Member role updated.", "success")
    return redirect(url_for("workspace.members"))


@workspace_bp.route("/workspace/members/<int:user_id>/remove", methods=["POST"])
@login_required
@permission_required("workspace.members.manage")
def remove_member_route(user_id):
    workspace, _ = require_workspace()
    membership = WorkspaceMembership.query.filter_by(workspace_id=workspace.id, user_id=user_id).first_or_404()
    try:
        remove_member(workspace, membership, current_user)
    except WorkspaceError as exc:
        flash(str(exc), "error")
    else:
        flash("Member removed from the workspace.", "success")
    return redirect(url_for("workspace.members"))


@workspace_bp.route("/workspace/members/add", methods=["POST"])
@login_required
@permission_required("workspace.members.manage")
def add_member_route():
    workspace, _ = require_workspace()
    email = (request.form.get("email") or "").strip().lower()
    user = User.query.filter(func.lower(User.email) == email).first()
    if user is None:
        flash("No registered user has this email. Send an invitation instead.", "error")
        return redirect(url_for("workspace.members"))
    try:
        add_member(workspace, user.id, request.form.get("role", "member"), current_user)
    except WorkspaceError as exc:
        flash(str(exc), "error")
    else:
        flash("Member added.", "success")
    return redirect(url_for("workspace.members"))


@workspace_bp.route("/workspace/teams", methods=["GET", "POST"])
@login_required
@permission_required("workspace.teams.manage")
def teams():
    workspace, _ = require_workspace()
    if request.method == "POST":
        try:
            create_team(workspace, {
                "name": request.form.get("name"),
                "description": request.form.get("description"),
                "lead_id": request.form.get("lead_id"),
                "member_ids": request.form.getlist("member_ids"),
            }, current_user)
        except WorkspaceError as exc:
            flash(str(exc), "error")
        else:
            flash("Team created.", "success")
        return redirect(url_for("workspace.teams"))
    team_list = Team.query.filter_by(workspace_id=workspace.id).order_by(Team.name).all()
    memberships = (
        WorkspaceMembership.query.filter_by(workspace_id=workspace.id)
        .join(WorkspaceMembership.user).order_by(User.name).all()
    )
    return render_template("workspace/teams.html", teams=team_list, memberships=memberships)


@workspace_bp.route("/workspace/teams/<int:team_id>/update", methods=["POST"])
@login_required
@permission_required("workspace.teams.manage")
def update_team_route(team_id):
    workspace, _ = require_workspace()
    team = Team.query.filter_by(id=team_id, workspace_id=workspace.id).first_or_404()
    try:
        update_team(team, {
            "name": request.form.get("name"),
            "description": request.form.get("description"),
            "lead_id": request.form.get("lead_id") or None,
        }, current_user)
    except WorkspaceError as exc:
        flash(str(exc), "error")
    else:
        flash("Team updated.", "success")
    return redirect(url_for("workspace.teams"))


@workspace_bp.route("/workspace/teams/<int:team_id>/delete", methods=["POST"])
@login_required
@permission_required("workspace.teams.manage")
def delete_team_route(team_id):
    workspace, _ = require_workspace()
    team = Team.query.filter_by(id=team_id, workspace_id=workspace.id).first_or_404()
    delete_team(team, current_user)
    flash("Team deleted.", "success")
    return redirect(url_for("workspace.teams"))


@workspace_bp.route("/workspace/teams/<int:team_id>/members", methods=["POST"])
@login_required
@permission_required("workspace.teams.manage")
def add_team_member_route(team_id):
    workspace, _ = require_workspace()
    team = Team.query.filter_by(id=team_id, workspace_id=workspace.id).first_or_404()
    user_id = to_int(request.form.get("user_id"))
    try:
        add_team_member(team, user_id, current_user)
    except WorkspaceError as exc:
        flash(str(exc), "error")
    else:
        flash("Team member added.", "success")
    return redirect(url_for("workspace.teams"))


@workspace_bp.route("/workspace/teams/<int:team_id>/members/<int:user_id>/remove", methods=["POST"])
@login_required
@permission_required("workspace.teams.manage")
def remove_team_member_route(team_id, user_id):
    workspace, _ = require_workspace()
    team = Team.query.filter_by(id=team_id, workspace_id=workspace.id).first_or_404()
    remove_team_member(team, user_id, current_user)
    flash("Team member removed.", "success")
    return redirect(url_for("workspace.teams"))


@workspace_bp.route("/workspace/activity")
@login_required
def activity():
    workspace, _ = require_workspace()
    page = max(1, request.args.get("page", 1, type=int))
    pagination = (
        ActivityEvent.query.filter_by(workspace_id=workspace.id)
        .order_by(ActivityEvent.created_at.desc())
        .paginate(page=page, per_page=30, error_out=False)
    )
    return render_template("workspace/activity.html", pagination=pagination)


@workspace_bp.route("/workspace/labels", methods=["POST"])
@login_required
@permission_required("workspace.labels.manage")
def create_label():
    workspace, _ = require_workspace()
    name = (request.form.get("name") or "").strip()[:50]
    if not name:
        flash("Label name is required.", "error")
        return redirect(url_for("workspace.settings"))
    existing = Label.query.filter(
        Label.workspace_id == workspace.id, func.lower(Label.name) == name.lower()
    ).first()
    if existing:
        flash("This label already exists.", "error")
        return redirect(url_for("workspace.settings"))
    label = Label(workspace_id=workspace.id, name=name, color=valid_color(request.form.get("color"), "#5b7fa6"))
    db.session.add(label)
    db.session.commit()
    flash("Label created.", "success")
    return redirect(url_for("workspace.settings"))


@workspace_bp.route("/workspace/labels/<int:label_id>/delete", methods=["POST"])
@login_required
@permission_required("workspace.labels.manage")
def delete_label(label_id):
    workspace, _ = require_workspace()
    label = Label.query.filter_by(id=label_id, workspace_id=workspace.id).first_or_404()
    for task in list(label_tasks(label)):
        task.labels.remove(label)
    db.session.delete(label)
    db.session.commit()
    flash("Label deleted.", "success")
    return redirect(url_for("workspace.settings"))


def label_tasks(label):
    from models.task import Task

    return Task.query.filter(Task.labels.any(Label.id == label.id)).all()


@workspace_bp.route("/workspace/templates/<int:template_id>/delete", methods=["POST"])
@login_required
@permission_required("workspace.templates.manage")
def delete_template(template_id):
    workspace, _ = require_workspace()
    template = ProjectTemplate.query.filter_by(id=template_id, workspace_id=workspace.id).first_or_404()
    log_audit(workspace.id, current_user.id, "project_template", template.id, "template.delete", template.name)
    db.session.delete(template)
    db.session.commit()
    flash("Template deleted.", "success")
    return redirect(url_for("workspace.settings"))
