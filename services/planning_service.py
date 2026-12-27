"""Milestones, goals, sprints and agile reporting helpers."""

from datetime import timedelta

from database import db
from models.base import utcnow
from models.project import Goal, Milestone, Project
from models.task import Task
from models.agile import Sprint
from services.audit import log_activity, log_audit
from utils.parsing import clean_text, parse_date, to_float, to_int


class PlanningError(ValueError):
    pass


# ---------------------------------------------------------------- milestones

def create_milestone(project, data, actor):
    title = clean_text(data.get("title"), 160)
    if not title:
        raise PlanningError("Milestone title is required.")
    try:
        due_date = parse_date(data.get("due_date"))
    except ValueError as exc:
        raise PlanningError(str(exc))
    milestone = Milestone(
        project_id=project.id,
        title=title,
        description=clean_text(data.get("description"), 2000) or None,
        due_date=due_date,
        created_by=actor.id,
    )
    db.session.add(milestone)
    db.session.flush()
    log_audit(project.workspace_id, actor.id, "milestone", milestone.id, "milestone.create", title)
    log_activity(project.workspace_id, project.id, None, actor.id, "milestone.created",
                 f"{actor.name} created milestone {title}")
    db.session.commit()
    return milestone


def update_milestone(milestone, data, actor):
    if "title" in data:
        title = clean_text(data.get("title"), 160)
        if not title:
            raise PlanningError("Milestone title is required.")
        milestone.title = title
    if "description" in data:
        milestone.description = clean_text(data.get("description"), 2000) or None
    if "due_date" in data:
        try:
            milestone.due_date = parse_date(data.get("due_date"))
        except ValueError as exc:
            raise PlanningError(str(exc))
    log_audit(milestone.project.workspace_id, actor.id, "milestone", milestone.id, "milestone.update", milestone.title)
    db.session.commit()
    return milestone


def set_milestone_completed(milestone, completed, actor):
    milestone.completed_at = utcnow() if completed else None
    log_activity(milestone.project.workspace_id, milestone.project_id, None, actor.id,
                 "milestone.completed" if completed else "milestone.reopened",
                 f"{actor.name} {'completed' if completed else 'reopened'} milestone {milestone.title}")
    db.session.commit()
    return milestone


def delete_milestone(milestone, actor):
    Task.query.filter_by(milestone_id=milestone.id).update({"milestone_id": None})
    log_audit(milestone.project.workspace_id, actor.id, "milestone", milestone.id, "milestone.delete", milestone.title)
    db.session.delete(milestone)
    db.session.commit()


# --------------------------------------------------------------------- goals

def create_goal(workspace, project, data, actor):
    title = clean_text(data.get("title"), 160)
    if not title:
        raise PlanningError("Goal title is required.")
    owner_id = to_int(data.get("owner_id"), actor.id)
    if workspace.membership_for(owner_id) is None:
        raise PlanningError("Goal owner must be a workspace member.")
    try:
        due_date = parse_date(data.get("due_date"))
    except ValueError as exc:
        raise PlanningError(str(exc))
    goal = Goal(
        workspace_id=workspace.id,
        project_id=project.id if project else None,
        title=title,
        description=clean_text(data.get("description"), 2000) or None,
        owner_id=owner_id,
        target_value=to_float(data.get("target_value")),
        current_value=to_float(data.get("current_value")),
        unit=clean_text(data.get("unit"), 30) or None,
        due_date=due_date,
    )
    db.session.add(goal)
    db.session.flush()
    log_activity(workspace.id, goal.project_id, None, actor.id, "goal.created", f"{actor.name} created goal {title}")
    db.session.commit()
    return goal


def update_goal(goal, data, actor):
    if "title" in data:
        title = clean_text(data.get("title"), 160)
        if not title:
            raise PlanningError("Goal title is required.")
        goal.title = title
    if "description" in data:
        goal.description = clean_text(data.get("description"), 2000) or None
    if "owner_id" in data:
        owner_id = to_int(data.get("owner_id"))
        if goal.project and goal.project.workspace.membership_for(owner_id) is None:
            raise PlanningError("Goal owner must be a workspace member.")
        goal.owner_id = owner_id
    if "target_value" in data:
        goal.target_value = to_float(data.get("target_value"))
    if "current_value" in data:
        goal.current_value = to_float(data.get("current_value"))
    if "unit" in data:
        goal.unit = clean_text(data.get("unit"), 30) or None
    if "due_date" in data:
        try:
            goal.due_date = parse_date(data.get("due_date"))
        except ValueError as exc:
            raise PlanningError(str(exc))
    if "status" in data and data.get("status") in ("active", "achieved", "archived"):
        goal.status = data.get("status")
    db.session.commit()
    return goal


def delete_goal(goal, actor):
    Task.query.filter_by(goal_id=goal.id).update({"goal_id": None})
    db.session.delete(goal)
    db.session.commit()


# ------------------------------------------------------------------- sprints

def create_sprint(project, data, actor):
    name = clean_text(data.get("name"), 120)
    if not name:
        raise PlanningError("Sprint name is required.")
    try:
        start_date = parse_date(data.get("start_date"))
        end_date = parse_date(data.get("end_date"))
    except ValueError as exc:
        raise PlanningError(str(exc))
    if start_date and end_date and start_date > end_date:
        raise PlanningError("Sprint end date must be after the start date.")
    if start_date and not end_date:
        end_date = start_date + timedelta(days=13)
    sprint = Sprint(
        workspace_id=project.workspace_id,
        project_id=project.id,
        name=name,
        goal=clean_text(data.get("goal"), 2000) or None,
        start_date=start_date,
        end_date=end_date,
    )
    db.session.add(sprint)
    db.session.flush()
    log_activity(project.workspace_id, project.id, None, actor.id, "sprint.created",
                 f"{actor.name} created sprint {name}")
    db.session.commit()
    return sprint


def update_sprint(sprint, data, actor):
    if "name" in data:
        name = clean_text(data.get("name"), 120)
        if not name:
            raise PlanningError("Sprint name is required.")
        sprint.name = name
    if "goal" in data:
        sprint.goal = clean_text(data.get("goal"), 2000) or None
    try:
        if "start_date" in data:
            sprint.start_date = parse_date(data.get("start_date"))
        if "end_date" in data:
            sprint.end_date = parse_date(data.get("end_date"))
    except ValueError as exc:
        raise PlanningError(str(exc))
    if sprint.start_date and sprint.end_date and sprint.start_date > sprint.end_date:
        raise PlanningError("Sprint end date must be after the start date.")
    db.session.commit()
    return sprint


def start_sprint(sprint, actor):
    if sprint.status != "planned":
        raise PlanningError("Only a planned sprint can be started.")
    active = Sprint.query.filter_by(project_id=sprint.project_id, status="active").first()
    if active and active.id != sprint.id:
        raise PlanningError(f"Sprint '{active.name}' is already active. Complete it first.")
    today = utcnow().date()
    sprint.status = "active"
    sprint.start_date = sprint.start_date or today
    sprint.end_date = sprint.end_date or (sprint.start_date + timedelta(days=13))
    log_activity(sprint.project.workspace_id, sprint.project_id, None, actor.id, "sprint.started",
                 f"{actor.name} started sprint {sprint.name}")
    db.session.commit()
    return sprint


def complete_sprint(sprint, actor, move_incomplete=True):
    if sprint.status == "completed":
        raise PlanningError("This sprint is already completed.")
    incomplete = [t for t in sprint.active_tasks if not t.is_done]
    if move_incomplete:
        for task in incomplete:
            task.sprint_id = None
    sprint.status = "completed"
    sprint.completed_at = utcnow()
    log_activity(sprint.project.workspace_id, sprint.project_id, None, actor.id, "sprint.completed",
                 f"{actor.name} completed sprint {sprint.name}")
    db.session.commit()
    return sprint


def delete_sprint(sprint, actor):
    Task.query.filter_by(sprint_id=sprint.id).update({"sprint_id": None})
    db.session.delete(sprint)
    db.session.commit()


def sprint_burndown(sprint):
    """Daily remaining story points based on task completion dates (real data)."""
    tasks = sprint.active_tasks
    total_points = sum((t.story_points or 0) for t in tasks)
    if sprint.start_date is None:
        start = (sprint.created_at or utcnow()).date()
    else:
        start = sprint.start_date
    end = sprint.end_date or (start + timedelta(days=13))
    today = utcnow().date()
    last_day = min(end, max(today, start))
    total_days = max(1, (end - start).days)
    series = []
    day = start
    while day <= last_day:
        burned = 0
        for task in tasks:
            if task.is_done and task.completed_at and task.completed_at.date() <= day:
                burned += task.story_points or 0
        remaining = max(0, total_points - burned)
        elapsed = (day - start).days
        ideal = round(total_points * max(0.0, 1 - elapsed / total_days), 1)
        series.append({
            "date": day.isoformat(),
            "remaining": remaining,
            "ideal": ideal,
            "completed_points": burned,
        })
        day += timedelta(days=1)
    return series


def sprint_report(sprint):
    tasks = sprint.active_tasks
    return {
        "sprint": sprint,
        "completed": [t for t in tasks if t.is_done],
        "incomplete": [t for t in tasks if not t.is_done],
        "total_tasks": len(tasks),
        "total_points": sprint.total_points,
        "completed_points": sprint.completed_points,
        "progress_percent": sprint.progress_percent,
        "burndown": sprint_burndown(sprint),
    }


def roadmap(projects):
    """Group milestones by quarter for the roadmap view."""
    entries = []
    for project in projects:
        for milestone in project.milestones:
            due = milestone.due_date
            quarter = f"Q{((due.month - 1) // 3) + 1} {due.year}" if due else "No date"
            entries.append({
                "project": project,
                "milestone": milestone,
                "quarter": quarter,
                "due_date": due,
                "task_count": len([t for t in milestone.tasks if t.archived_at is None]),
                "progress": milestone.progress_percent,
            })
    entries.sort(key=lambda e: (e["due_date"] is None, e["due_date"] or utcnow().date()))
    return entries
