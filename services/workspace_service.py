"""Workspace, membership and team management."""

from database import db
from models.project import Project, ProjectMember
from models.task import Task, TaskAssignee
from models.user import User
from models.workspace import Invitation, Team, TeamMembership, Workspace, WorkspaceMembership
from services.audit import log_audit
from services.notification_service import notify
from services.workflow_service import ensure_default_workflow
from utils.parsing import clean_text, slugify, to_float, to_int, valid_color


class WorkspaceError(ValueError):
    pass


ASSIGNABLE_ROLES = ("admin", "project_manager", "team_lead", "member", "guest")


def create_workspace(user, name, description=None, color=None):
    name = clean_text(name, 120)
    if len(name) < 2:
        raise WorkspaceError("Workspace name must be at least 2 characters.")
    base_slug = slugify(name, 60)
    slug = base_slug
    counter = 2
    while Workspace.query.filter_by(slug=slug).first():
        slug = f"{base_slug}-{counter}"
        counter += 1
    workspace = Workspace(
        name=name,
        slug=slug,
        description=clean_text(description, 1000) or None,
        color=valid_color(color),
        owner_id=user.id,
    )
    db.session.add(workspace)
    db.session.flush()
    db.session.add(WorkspaceMembership(workspace_id=workspace.id, user_id=user.id, role="owner"))
    ensure_default_workflow(workspace, commit=False)
    log_audit(workspace.id, user.id, "workspace", workspace.id, "workspace.create", name)
    db.session.commit()
    return workspace


def update_workspace(workspace, data, actor):
    if "name" in data:
        name = clean_text(data.get("name"), 120)
        if len(name) < 2:
            raise WorkspaceError("Workspace name must be at least 2 characters.")
        workspace.name = name
    if "description" in data:
        workspace.description = clean_text(data.get("description"), 1000) or None
    if "color" in data:
        workspace.color = valid_color(data.get("color"), workspace.color)
    if "capacity_hours" in data:
        capacity = to_float(data.get("capacity_hours"))
        if capacity is None or capacity <= 0 or capacity > 168:
            raise WorkspaceError("Weekly capacity must be between 1 and 168 hours.")
        workspace.capacity_hours = capacity
    if "timezone" in data:
        workspace.timezone = clean_text(data.get("timezone"), 64) or "UTC"
    if "week_start" in data:
        week_start = to_int(data.get("week_start"), 0)
        if week_start not in range(0, 7):
            raise WorkspaceError("Week start must be between 0 (Monday) and 6 (Sunday).")
        workspace.week_start = week_start
    log_audit(workspace.id, actor.id, "workspace", workspace.id, "workspace.update", workspace.name)
    db.session.commit()
    return workspace


def add_member(workspace, user_id, role, actor):
    if role not in ASSIGNABLE_ROLES:
        raise WorkspaceError("Invalid role.")
    actor_membership = workspace.membership_for(actor.id)
    if actor_membership is None:
        raise WorkspaceError("Not a workspace member.")
    if role == "admin" and actor_membership.role != "owner":
        raise WorkspaceError("Only the workspace owner can add an administrator.")
    user = db.session.get(User, user_id)
    if user is None or not user.is_active:
        raise WorkspaceError("User not found.")
    existing = workspace.membership_for(user_id)
    if existing:
        raise WorkspaceError("This user is already a workspace member.")
    membership = WorkspaceMembership(workspace_id=workspace.id, user_id=user.id, role=role)
    db.session.add(membership)
    log_audit(workspace.id, actor.id, "workspace_member", user.id, "workspace.member.add", f"{user.email} as {role}")
    notify(
        user.id, f"Added to {workspace.name}",
        f"{actor.name} added you as {role.replace('_', ' ')}.",
        category="workspace", url="/dashboard", workspace_id=workspace.id, actor_id=actor.id,
    )
    db.session.commit()
    return membership


def change_member_role(workspace, membership, role, actor):
    if role not in ASSIGNABLE_ROLES:
        raise WorkspaceError("Invalid role.")
    if membership.role == "owner":
        raise WorkspaceError("The workspace owner role cannot be changed.")
    actor_membership = workspace.membership_for(actor.id)
    if actor_membership is None or actor_membership.role not in ("owner", "admin"):
        raise WorkspaceError("You cannot change roles.")
    if role == "admin" and actor_membership.role != "owner":
        raise WorkspaceError("Only the workspace owner can grant administrator access.")
    if membership.role == "admin" and actor_membership.role != "owner":
        raise WorkspaceError("Only the workspace owner can change an administrator role.")
    membership.role = role
    log_audit(workspace.id, actor.id, "workspace_member", membership.user_id, "workspace.member.role", role)
    notify(
        membership.user_id, f"Role updated in {workspace.name}",
        f"{actor.name} changed your role to {role.replace('_', ' ')}.",
        category="workspace", url="/dashboard", workspace_id=workspace.id, actor_id=actor.id,
    )
    db.session.commit()
    return membership


def remove_member(workspace, membership, actor):
    if membership.role == "owner":
        raise WorkspaceError("The workspace owner cannot be removed.")
    user_id = membership.user_id
    # Remove project memberships, team memberships, and unassign tasks in this workspace.
    project_ids = [p.id for p in Project.query.filter_by(workspace_id=workspace.id).all()]
    if project_ids:
        ProjectMember.query.filter(
            ProjectMember.project_id.in_(project_ids), ProjectMember.user_id == user_id
        ).delete(synchronize_session=False)
        task_ids = [row[0] for row in db.session.query(Task.id).filter(Task.workspace_id == workspace.id).all()]
        if task_ids:
            TaskAssignee.query.filter(TaskAssignee.task_id.in_(task_ids), TaskAssignee.user_id == user_id).delete(synchronize_session=False)
            Task.query.filter(Task.workspace_id == workspace.id, Task.assigned_to == user_id).update({"assigned_to": None})
    team_ids = [t.id for t in Team.query.filter_by(workspace_id=workspace.id).all()]
    if team_ids:
        TeamMembership.query.filter(TeamMembership.team_id.in_(team_ids), TeamMembership.user_id == user_id).delete(synchronize_session=False)
    db.session.delete(membership)
    log_audit(workspace.id, actor.id, "workspace_member", user_id, "workspace.member.remove", f"user {user_id}")
    db.session.commit()


def create_team(workspace, data, actor):
    name = clean_text(data.get("name"), 100)
    if not name:
        raise WorkspaceError("Team name is required.")
    if Team.query.filter_by(workspace_id=workspace.id, name=name).first():
        raise WorkspaceError("A team with this name already exists.")
    lead_id = to_int(data.get("lead_id"))
    if lead_id and workspace.membership_for(lead_id) is None:
        raise WorkspaceError("Team lead must be a workspace member.")
    team = Team(workspace_id=workspace.id, name=name, description=clean_text(data.get("description"), 1000) or None, lead_id=lead_id or None)
    db.session.add(team)
    db.session.flush()
    for raw in data.get("member_ids") or []:
        uid = to_int(raw)
        if uid and workspace.membership_for(uid):
            db.session.add(TeamMembership(team_id=team.id, user_id=uid, role="lead" if uid == lead_id else "member"))
    if lead_id and not TeamMembership.query.filter_by(team_id=team.id, user_id=lead_id).first():
        db.session.add(TeamMembership(team_id=team.id, user_id=lead_id, role="lead"))
    log_audit(workspace.id, actor.id, "team", team.id, "team.create", name)
    db.session.commit()
    return team


def update_team(team, data, actor):
    if "name" in data:
        name = clean_text(data.get("name"), 100)
        if not name:
            raise WorkspaceError("Team name is required.")
        clash = Team.query.filter(Team.workspace_id == team.workspace_id, Team.name == name, Team.id != team.id).first()
        if clash:
            raise WorkspaceError("A team with this name already exists.")
        team.name = name
    if "description" in data:
        team.description = clean_text(data.get("description"), 1000) or None
    if "lead_id" in data:
        lead_id = to_int(data.get("lead_id"))
        if lead_id and team.workspace.membership_for(lead_id) is None:
            raise WorkspaceError("Team lead must be a workspace member.")
        team.lead_id = lead_id or None
        if lead_id:
            existing = TeamMembership.query.filter_by(team_id=team.id, user_id=lead_id).first()
            if existing:
                existing.role = "lead"
            else:
                db.session.add(TeamMembership(team_id=team.id, user_id=lead_id, role="lead"))
    log_audit(team.workspace_id, actor.id, "team", team.id, "team.update", team.name)
    db.session.commit()
    return team


def delete_team(team, actor):
    Project.query.filter_by(team_id=team.id).update({"team_id": None})
    db.session.delete(team)
    db.session.commit()


def add_team_member(team, user_id, actor):
    if team.workspace.membership_for(user_id) is None:
        raise WorkspaceError("User must be a workspace member.")
    if TeamMembership.query.filter_by(team_id=team.id, user_id=user_id).first():
        return
    db.session.add(TeamMembership(team_id=team.id, user_id=user_id))
    db.session.commit()


def remove_team_member(team, user_id, actor):
    membership = TeamMembership.query.filter_by(team_id=team.id, user_id=user_id).first()
    if membership:
        db.session.delete(membership)
        db.session.commit()
