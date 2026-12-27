"""Project domain logic, templates, and membership."""

import json
import re
from datetime import timedelta

from database import db
from models.base import utcnow
from models.project import (
    Goal,
    Milestone,
    Project,
    ProjectMember,
    ProjectTemplate,
    PROJECT_PRIORITIES,
    PROJECT_STATUSES,
)
from models.task import Task
from models.workspace import Team, WorkspaceMembership
from services.audit import log_activity, log_audit
from utils.parsing import (
    clean_text,
    json_dump,
    json_load,
    parse_bool,
    parse_date,
    to_int,
    valid_color,
)


class ProjectError(ValueError):
    pass


BUILTIN_TEMPLATES = [
    {
        "name": "Software release",
        "description": "Plan, build, test and ship a software release.",
        "structure": {
            "milestones": [
                {"title": "Scope locked", "offset_days": 7},
                {"title": "Feature complete", "offset_days": 21},
                {"title": "Release ready", "offset_days": 35},
            ],
            "tasks": [
                {"title": "Define release scope and success metrics", "priority": "high", "estimate_hours": 6, "offset_days": 3, "milestone": 0},
                {"title": "Design solution and review architecture", "priority": "high", "estimate_hours": 10, "offset_days": 7, "milestone": 0},
                {"title": "Implement core feature work", "priority": "high", "estimate_hours": 40, "offset_days": 18, "milestone": 1},
                {"title": "Write automated tests", "priority": "medium", "estimate_hours": 12, "offset_days": 21, "milestone": 1},
                {"title": "Run QA and fix defects", "priority": "high", "estimate_hours": 16, "offset_days": 28, "milestone": 2},
                {"title": "Prepare release notes and deploy", "priority": "medium", "estimate_hours": 5, "offset_days": 35, "milestone": 2},
            ],
        },
    },
    {
        "name": "Marketing campaign",
        "description": "Launch a coordinated marketing campaign.",
        "structure": {
            "milestones": [
                {"title": "Campaign brief approved", "offset_days": 5},
                {"title": "Assets ready", "offset_days": 15},
                {"title": "Campaign live", "offset_days": 21},
            ],
            "tasks": [
                {"title": "Write campaign brief and target audience", "priority": "high", "estimate_hours": 6, "offset_days": 5, "milestone": 0},
                {"title": "Produce landing page and copy", "priority": "high", "estimate_hours": 14, "offset_days": 12, "milestone": 1},
                {"title": "Create social and email assets", "priority": "medium", "estimate_hours": 10, "offset_days": 15, "milestone": 1},
                {"title": "Set up tracking and analytics", "priority": "medium", "estimate_hours": 4, "offset_days": 18, "milestone": 2},
                {"title": "Launch campaign and monitor results", "priority": "high", "estimate_hours": 6, "offset_days": 21, "milestone": 2},
            ],
        },
    },
    {
        "name": "Client onboarding",
        "description": "Structured onboarding for a new client.",
        "structure": {
            "milestones": [
                {"title": "Kickoff complete", "offset_days": 3},
                {"title": "Access and setup complete", "offset_days": 10},
                {"title": "Handover accepted", "offset_days": 20},
            ],
            "tasks": [
                {"title": "Schedule kickoff and confirm stakeholders", "priority": "high", "estimate_hours": 3, "offset_days": 3, "milestone": 0},
                {"title": "Collect requirements and success criteria", "priority": "high", "estimate_hours": 5, "offset_days": 5, "milestone": 0},
                {"title": "Set up accounts and data access", "priority": "medium", "estimate_hours": 4, "offset_days": 10, "milestone": 1},
                {"title": "Configure workspace and templates", "priority": "medium", "estimate_hours": 4, "offset_days": 12, "milestone": 1},
                {"title": "Run training and write handover notes", "priority": "medium", "estimate_hours": 6, "offset_days": 20, "milestone": 2},
            ],
        },
    },
]


def ensure_builtin_templates():
    existing = ProjectTemplate.query.filter_by(is_builtin=True).count()
    if existing:
        return
    for item in BUILTIN_TEMPLATES:
        db.session.add(ProjectTemplate(
            name=item["name"],
            description=item["description"],
            structure=json_dump(item["structure"]),
            is_builtin=True,
        ))
    db.session.commit()


def make_project_key(workspace_id, title, requested=None):
    base = re.sub(r"[^A-Za-z0-9]", "", requested or title or "")[:6].upper()
    if len(base) < 2:
        base = "PRJ"
    key = base
    counter = 2
    while Project.query.filter_by(workspace_id=workspace_id, key=key).first():
        suffix = str(counter)
        key = (base[: 6 - len(suffix)] if len(base) + len(suffix) > 6 else base) + suffix
        counter += 1
    return key


def workspace_user_ids(workspace_id):
    return {
        row[0]
        for row in db.session.query(WorkspaceMembership.user_id).filter_by(workspace_id=workspace_id).all()
    }


def create_project(workspace, data, actor, template=None, commit=True):
    title = clean_text(data.get("title") or data.get("name"), 200)
    if not title:
        raise ProjectError("Project name is required.")
    status = clean_text(data.get("status"), 20).lower() or "planning"
    if status not in PROJECT_STATUSES:
        raise ProjectError("Invalid project status.")
    priority = clean_text(data.get("priority"), 20).lower() or "medium"
    if priority not in PROJECT_PRIORITIES:
        raise ProjectError("Invalid project priority.")
    try:
        start_date = parse_date(data.get("start_date"))
        deadline = parse_date(data.get("deadline"))
    except ValueError as exc:
        raise ProjectError(str(exc))
    if start_date and deadline and start_date > deadline:
        raise ProjectError("The deadline must be on or after the start date.")

    valid_users = workspace_user_ids(workspace.id)
    owner_id = to_int(data.get("owner_id"), actor.id)
    if owner_id not in valid_users:
        raise ProjectError("Project owner must be a workspace member.")
    team_id = to_int(data.get("team_id"))
    if team_id:
        team = db.session.get(Team, team_id)
        if team is None or team.workspace_id != workspace.id:
            raise ProjectError("Team does not belong to this workspace.")
        team_id = team.id

    project = Project(
        workspace_id=workspace.id,
        title=title,
        key=make_project_key(workspace.id, title, data.get("key")),
        description=clean_text(data.get("description"), 5000) or None,
        created_by=actor.id,
        owner_id=owner_id,
        team_id=team_id,
        status=status,
        priority=priority,
        color=valid_color(data.get("color")),
        start_date=start_date,
        deadline=deadline,
        is_private=parse_bool(data.get("is_private")),
        archived_at=utcnow() if status == "archived" else None,
        template_id=template.id if template else None,
    )
    db.session.add(project)
    db.session.flush()

    members = {actor.id: "manager", owner_id: "manager"}
    for raw in data.get("member_ids") or []:
        uid = to_int(raw)
        if uid in valid_users:
            members.setdefault(uid, "member")
    for uid, role in members.items():
        db.session.add(ProjectMember(project_id=project.id, user_id=uid, role=role))

    log_audit(workspace.id, actor.id, "project", project.id, "project.create", project.title)
    log_activity(workspace.id, project.id, None, actor.id, "project.created", f"{actor.name} created project {project.title}")

    if template is not None:
        apply_project_template(project, template, actor, commit=False)
    if commit:
        db.session.commit()
    return project


def apply_project_template(project, template, actor, commit=True):
    structure = json_load(template.structure, {}) or {}
    base_date = project.start_date or utcnow().date()
    milestones = []
    for item in structure.get("milestones", []):
        offset = to_int(item.get("offset_days"), 0) or 0
        milestone = Milestone(
            project_id=project.id,
            title=clean_text(item.get("title"), 160) or "Milestone",
            description=clean_text(item.get("description"), 2000) or None,
            due_date=base_date + timedelta(days=offset),
            created_by=actor.id,
        )
        db.session.add(milestone)
        milestones.append(milestone)
    db.session.flush()
    from services.task_service import create_task  # local import avoids a cycle

    for item in structure.get("tasks", []):
        offset = to_int(item.get("offset_days"))
        milestone = milestones[to_int(item.get("milestone"))] if item.get("milestone") is not None and to_int(item.get("milestone")) is not None and to_int(item.get("milestone")) < len(milestones) else None
        data = {
            "title": clean_text(item.get("title"), 200) or "Task",
            "description": clean_text(item.get("description"), 5000) or None,
            "priority": item.get("priority", "medium"),
            "estimate_hours": item.get("estimate_hours"),
            "due_date": base_date + timedelta(days=offset) if offset is not None else None,
            "start_date": base_date if offset is not None else None,
            "milestone_id": milestone.id if milestone else None,
            "assignees": [project.owner_id or actor.id],
            "labels": item.get("labels") or [],
        }
        create_task(project.workspace, project, data, actor, commit=False, notify_assignees=False)
    log_activity(project.workspace_id, project.id, None, actor.id, "project.template_applied",
                 f"{actor.name} applied template {template.name}")
    if commit:
        db.session.commit()
    return project


def update_project(project, data, actor):
    workspace = project.workspace
    if "title" in data:
        title = clean_text(data.get("title"), 200)
        if not title:
            raise ProjectError("Project name is required.")
        project.title = title
    if "description" in data:
        project.description = clean_text(data.get("description"), 5000) or None
    if "key" in data and data.get("key"):
        key = re.sub(r"[^A-Za-z0-9]", "", data.get("key"))[:6].upper()
        if len(key) < 2:
            raise ProjectError("Project key must be 2-6 letters or numbers.")
        clash = Project.query.filter(Project.workspace_id == workspace.id, Project.key == key, Project.id != project.id).first()
        if clash:
            raise ProjectError("This project key is already in use.")
        project.key = key
    if "status" in data:
        status = clean_text(data.get("status"), 20).lower()
        if status not in PROJECT_STATUSES:
            raise ProjectError("Invalid project status.")
        project.status = status
        project.archived_at = utcnow() if status == "archived" else None
    if "priority" in data:
        priority = clean_text(data.get("priority"), 20).lower()
        if priority not in PROJECT_PRIORITIES:
            raise ProjectError("Invalid project priority.")
        project.priority = priority
    if "color" in data:
        project.color = valid_color(data.get("color"), project.color)
    try:
        if "start_date" in data:
            project.start_date = parse_date(data.get("start_date"))
        if "deadline" in data:
            project.deadline = parse_date(data.get("deadline"))
    except ValueError as exc:
        raise ProjectError(str(exc))
    if project.start_date and project.deadline and project.start_date > project.deadline:
        raise ProjectError("The deadline must be on or after the start date.")
    if "is_private" in data:
        project.is_private = parse_bool(data.get("is_private"))
    if "owner_id" in data:
        owner_id = to_int(data.get("owner_id"))
        if owner_id not in workspace_user_ids(workspace.id):
            raise ProjectError("Project owner must be a workspace member.")
        project.owner_id = owner_id
    if "team_id" in data:
        team_id = to_int(data.get("team_id"))
        if team_id:
            team = db.session.get(Team, team_id)
            if team is None or team.workspace_id != workspace.id:
                raise ProjectError("Team does not belong to this workspace.")
            project.team_id = team_id
        else:
            project.team_id = None
    log_audit(workspace.id, actor.id, "project", project.id, "project.update", project.title)
    log_activity(workspace.id, project.id, None, actor.id, "project.updated", f"{actor.name} updated project {project.title}")
    db.session.commit()
    return project


def set_project_status(project, status, actor):
    if status not in PROJECT_STATUSES:
        raise ProjectError("Invalid project status.")
    project.status = status
    project.archived_at = utcnow() if status == "archived" else None
    action = "project.archived" if status == "archived" else "project.restored" if status != "archived" else "project.updated"
    log_audit(project.workspace_id, actor.id, "project", project.id, action, project.title)
    log_activity(project.workspace_id, project.id, None, actor.id, action,
                 f"{actor.name} set {project.title} to {status.replace('_', ' ')}")
    db.session.commit()
    return project


def delete_project(project, actor):
    workspace_id = project.workspace_id
    title = project.title
    log_audit(workspace_id, actor.id, "project", project.id, "project.delete", title)
    db.session.delete(project)
    db.session.commit()


def add_project_member(project, user_id, role, actor):
    if role not in ("manager", "member", "viewer"):
        raise ProjectError("Invalid project role.")
    if user_id not in workspace_user_ids(project.workspace_id):
        raise ProjectError("User must be a member of this workspace.")
    if project.workspace.membership_for(user_id).role == "guest" and role != "viewer":
        raise ProjectError("Guests can only be project viewers.")
    existing = project.member_for(user_id)
    if existing:
        existing.role = role
    else:
        db.session.add(ProjectMember(project_id=project.id, user_id=user_id, role=role))
    if role != "viewer":
        for uid in (user_id,):
            membership = project.workspace.membership_for(uid)
            if membership and membership.role == "guest":
                raise ProjectError("A guest cannot be added as an editor. Change their workspace role first.")
    log_audit(project.workspace_id, actor.id, "project", project.id, "project.member.add", f"user {user_id} as {role}")
    db.session.commit()


def remove_project_member(project, member, actor):
    if member.user_id == project.owner_id:
        raise ProjectError("Assign a new project owner before removing this member.")
    db.session.delete(member)
    log_audit(project.workspace_id, actor.id, "project", project.id, "project.member.remove", f"user {member.user_id}")
    db.session.commit()


def save_project_as_template(project, name, actor):
    name = clean_text(name, 120)
    if not name:
        raise ProjectError("Template name is required.")
    milestones = list(project.milestones)
    base = project.start_date or utcnow().date()
    milestone_index = {m.id: i for i, m in enumerate(milestones)}
    structure = {
        "milestones": [
            {
                "title": m.title,
                "description": m.description,
                "offset_days": max(0, (m.due_date - base).days) if m.due_date else 7,
            }
            for m in milestones
        ],
        "tasks": [
            {
                "title": t.title,
                "description": t.description,
                "priority": t.priority,
                "estimate_hours": t.estimate_hours,
                "offset_days": max(0, ((t.due_date.date() if t.due_date else base) - base).days),
                "milestone": milestone_index.get(t.milestone_id),
                "labels": [l.name for l in t.labels],
            }
            for t in Task.query.filter_by(project_id=project.id, archived_at=None, is_template=False).order_by(Task.position).all()
        ],
    }
    template = ProjectTemplate(
        workspace_id=project.workspace_id,
        name=name,
        description=f"Saved from project {project.title}",
        structure=json_dump(structure),
        created_by=actor.id,
    )
    db.session.add(template)
    log_audit(project.workspace_id, actor.id, "project_template", None, "template.create", name)
    db.session.commit()
    return template


def accessible_project_ids(workspace, user, membership):
    """Return accessible project IDs, or None when the user can see all projects."""
    if membership is None:
        return []
    if membership.role in ("owner", "admin"):
        return None
    public_ids = {
        row[0]
        for row in db.session.query(Project.id)
        .filter(Project.workspace_id == workspace.id, Project.is_private.is_(False))
        .all()
    }
    member_ids = {
        row[0]
        for row in db.session.query(ProjectMember.project_id)
        .join(Project, Project.id == ProjectMember.project_id)
        .filter(Project.workspace_id == workspace.id, ProjectMember.user_id == user.id)
        .all()
    }
    return sorted(public_ids | member_ids)
