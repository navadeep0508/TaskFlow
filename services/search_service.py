"""Workspace-scoped search."""

from sqlalchemy import or_

from database import db
from models.project import Project
from models.task import Task
from models.workspace import WorkspaceMembership
from services.project_service import accessible_project_ids
from services.task_service import query_tasks
from utils.parsing import clean_text


def search_workspace(workspace, user, membership, filters):
    term = clean_text(filters.get("q"))
    scope = accessible_project_ids(workspace, user, membership)
    result = {"q": term, "projects": [], "tasks": [], "members": [], "task_total": 0}
    if not term:
        return result

    pattern = f"%{term}%"
    projects_query = Project.query.filter(
        Project.workspace_id == workspace.id,
        or_(Project.title.ilike(pattern), Project.description.ilike(pattern), Project.key.ilike(pattern)),
    )
    if scope is not None:
        if scope:
            projects_query = projects_query.filter(Project.id.in_(scope))
        else:
            projects_query = projects_query.filter(db.false())
    if clean_text(filters.get("status")):
        projects_query = projects_query.filter(Project.status == clean_text(filters.get("status")))
    if clean_text(filters.get("priority")):
        projects_query = projects_query.filter(Project.priority == clean_text(filters.get("priority")))
    result["projects"] = projects_query.order_by(Project.updated_at.desc()).limit(12).all()

    task_filters = dict(filters)
    task_filters["q"] = term
    task_filters.setdefault("sort_by", "updated_at")
    task_filters["order"] = "desc"
    task_query = query_tasks(workspace.id, task_filters, accessible_project_ids=scope)
    result["task_total"] = task_query.count()
    result["tasks"] = task_query.limit(30).all()

    member_query = (
        WorkspaceMembership.query.join(WorkspaceMembership.user)
        .filter(
            WorkspaceMembership.workspace_id == workspace.id,
            or_(
                db.func.lower(db.text("users.name")).like(f"%{term.lower()}%"),
                db.func.lower(db.text("users.email")).like(f"%{term.lower()}%"),
            ),
        )
        .limit(8)
    )
    result["members"] = [m.user for m in member_query.all() if m.user is not None]
    return result
