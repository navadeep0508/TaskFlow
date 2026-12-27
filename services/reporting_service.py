"""Dashboard metrics, workload and reporting calculated from database rows."""

from collections import defaultdict
from datetime import timedelta

from sqlalchemy import func, or_

from database import db
from models.agile import Sprint, TimeEntry
from models.base import utcnow
from models.governance import ActivityEvent
from models.project import Milestone, Project
from models.task import Label, Task, TaskAssignee, WorkflowStatus
from models.workspace import Team, WorkspaceMembership
from models.user import User
from services.project_service import accessible_project_ids
from services.time_service import time_report


def _scoped_project_ids(workspace, user, membership):
    return accessible_project_ids(workspace, user, membership)


def _project_filter(query, model, project_ids):
    query = query.filter(model.workspace_id == project_ids["workspace_id"])
    if project_ids["ids"] is not None:
        if not project_ids["ids"]:
            return query.filter(db.false())
        query = query.filter(model.project_id.in_(project_ids["ids"]))
    return query


def _scope(workspace, user, membership):
    return {"workspace_id": workspace.id, "ids": accessible_project_ids(workspace, user, membership)}


def _task_base(scope):
    query = Task.query.filter(
        Task.workspace_id == scope["workspace_id"],
        Task.is_template.is_(False),
        Task.archived_at.is_(None),
    )
    if scope["ids"] is not None:
        if not scope["ids"]:
            return query.filter(db.false())
        query = query.filter(Task.project_id.in_(scope["ids"]))
    return query


def task_trend(scope, days=14):
    start = (utcnow() - timedelta(days=days - 1)).date()
    base = _task_base(scope)
    created = defaultdict(int)
    completed = defaultdict(int)
    for row in (
        base.with_entities(func.date(Task.created_at).label("d"), func.count(Task.id))
        .filter(Task.created_at >= start)
        .group_by(func.date(Task.created_at))
        .all()
    ):
        created[str(row[0])] = row[1]
    for row in (
        base.with_entities(func.date(Task.completed_at).label("d"), func.count(Task.id))
        .filter(Task.completed_at.isnot(None), Task.completed_at >= start)
        .group_by(func.date(Task.completed_at))
        .all()
    ):
        completed[str(row[0])] = row[1]
    series = []
    for i in range(days):
        day = (start + timedelta(days=i)).isoformat()
        series.append({"date": day, "created": created.get(day, 0), "completed": completed.get(day, 0)})
    return series


def workload_report(workspace, scope=None, period_start=None, period_end=None, team_id=None, user_id=None):
    """Workload uses estimated remaining hours and logged hours, not task counts alone."""
    scope = scope or {"workspace_id": workspace.id, "ids": None}
    today = utcnow().date()
    period_end = period_end or today
    period_start = period_start or (period_end - timedelta(days=6))
    days = max(1, (period_end - period_start).days + 1)
    now = utcnow()

    memberships = [
        m for m in workspace.memberships
        if m.user is not None and m.user.is_active and m.role != "guest"
    ]
    if user_id:
        memberships = [m for m in memberships if m.user_id == user_id]
    if team_id:
        allowed = {
            row[0]
            for row in db.session.query(TeamMembership.user_id).filter_by(team_id=team_id).all()
        }
        memberships = [m for m in memberships if m.user_id in allowed]
    member_ids = [m.user_id for m in memberships]

    task_query = _task_base(scope).filter(Task.status_category != "done")
    if member_ids:
        task_query = task_query.filter(Task.id.in_(
            db.session.query(TaskAssignee.task_id).filter(TaskAssignee.user_id.in_(member_ids))
        ))
    else:
        task_query = task_query.filter(db.false())

    rows = (
        task_query.with_entities(
            TaskAssignee.user_id,
            Task.project_id,
            func.count(func.distinct(Task.id)),
            func.coalesce(func.sum(Task.estimate_hours), 0.0),
            func.coalesce(func.sum(db.case((Task.priority.in_(["high", "urgent"]), 1), else_=0)), 0),
        )
        .join(TaskAssignee, TaskAssignee.task_id == Task.id)
        .group_by(TaskAssignee.user_id, Task.project_id)
        .all()
    )

    per_user = defaultdict(lambda: {
        "open_tasks": 0, "estimate_hours": 0.0, "high_priority": 0,
        "overdue_tasks": 0, "projects": [],
    })
    project_names = {p.id: p.title for p in Project.query.filter_by(workspace_id=workspace.id).all()}
    for uid, pid, count, estimate, high in rows:
        data = per_user[uid]
        data["open_tasks"] += count
        data["estimate_hours"] += float(estimate or 0)
        data["high_priority"] += int(high or 0)
        data["projects"].append({
            "project_id": pid,
            "project_name": project_names.get(pid, "Unknown"),
            "open_tasks": count,
            "estimate_hours": round(float(estimate or 0), 1),
        })

    overdue_rows = (
        task_query.filter(Task.due_date.isnot(None), Task.due_date < now)
        .with_entities(TaskAssignee.user_id, func.count(func.distinct(Task.id)))
        .join(TaskAssignee, TaskAssignee.task_id == Task.id)
        .group_by(TaskAssignee.user_id)
        .all()
    )
    for uid, count in overdue_rows:
        per_user[uid]["overdue_tasks"] = count

    logged_rows = (
        db.session.query(TimeEntry.user_id, func.coalesce(func.sum(TimeEntry.duration_minutes), 0.0))
        .filter(
            TimeEntry.workspace_id == workspace.id,
            TimeEntry.ended_at.isnot(None),
            TimeEntry.duration_minutes.isnot(None),
            TimeEntry.started_at >= period_start,
            TimeEntry.started_at < period_end + timedelta(days=1),
        )
        .group_by(TimeEntry.user_id)
        .all()
    )
    logged = {uid: float(minutes or 0) / 60.0 for uid, minutes in logged_rows}

    member_rows = []
    for membership in sorted(memberships, key=lambda m: m.user.name.lower()):
        user = membership.user
        data = per_user.get(user.id, {
            "open_tasks": 0, "estimate_hours": 0.0, "high_priority": 0,
            "overdue_tasks": 0, "projects": [],
        })
        pref = user.preference
        weekly_capacity = (pref.capacity_hours if pref and pref.capacity_hours else workspace.capacity_hours) or 40.0
        capacity = round(weekly_capacity * days / 7.0, 1)
        logged_hours = round(logged.get(user.id, 0.0), 2)
        assigned = round(data["estimate_hours"], 1)
        utilization = round((max(assigned, logged_hours) / capacity) * 100, 1) if capacity > 0 else 0
        if utilization > 110:
            load = "overloaded"
        elif utilization > 85:
            load = "at_capacity"
        elif utilization > 40:
            load = "balanced"
        else:
            load = "available"
        member_rows.append({
            "user_id": user.id,
            "name": user.name,
            "email": user.email,
            "role": membership.role,
            "role_label": membership.role.replace("_", " ").title(),
            "open_tasks": data["open_tasks"],
            "overdue_tasks": data["overdue_tasks"],
            "high_priority": data["high_priority"],
            "estimate_hours": assigned,
            "logged_hours": logged_hours,
            "capacity_hours": capacity,
            "utilization_percent": utilization,
            "load": load,
            "projects": sorted(data["projects"], key=lambda p: p["estimate_hours"], reverse=True),
        })

    team_rows = []
    for team in workspace.teams:
        team_member_ids = {tm.user_id for tm in team.memberships}
        rows_for_team = [m for m in member_rows if m["user_id"] in team_member_ids]
        capacity = round(sum(m["capacity_hours"] for m in rows_for_team), 1)
        assigned = round(sum(m["estimate_hours"] for m in rows_for_team), 1)
        team_rows.append({
            "team_id": team.id,
            "name": team.name,
            "members": len(rows_for_team),
            "open_tasks": sum(m["open_tasks"] for m in rows_for_team),
            "overdue_tasks": sum(m["overdue_tasks"] for m in rows_for_team),
            "estimate_hours": assigned,
            "logged_hours": round(sum(m["logged_hours"] for m in rows_for_team), 2),
            "capacity_hours": capacity,
            "utilization_percent": round((assigned / capacity) * 100, 1) if capacity else 0,
        })
    return {
        "members": member_rows,
        "teams": team_rows,
        "period_start": period_start,
        "period_end": period_end,
        "days": days,
    }


def workspace_dashboard(workspace, user, membership):
    scope = _scope(workspace, user, membership)
    projects_query = Project.query.filter(Project.workspace_id == workspace.id)
    if scope["ids"] is not None:
        projects_query = projects_query.filter(Project.id.in_(scope["ids"])) if scope["ids"] else projects_query.filter(db.false())
    projects = projects_query.order_by(Project.updated_at.desc()).all()
    project_ids = [p.id for p in projects]

    task_base = _task_base(scope)
    now = utcnow()
    open_query = task_base.filter(Task.status_category != "done")
    total_tasks = task_base.count()
    completed_tasks = task_base.filter(Task.status_category == "done").count()
    open_tasks = open_query.count()
    overdue_tasks = open_query.filter(Task.due_date.isnot(None), Task.due_date < now).count()

    upcoming = (
        open_query.filter(Task.due_date.isnot(None), Task.due_date >= now, Task.due_date <= now + timedelta(days=7))
        .order_by(Task.due_date.asc())
        .limit(8)
        .all()
    )
    my_open = (
        open_query.filter(or_(Task.assigned_to == user.id, Task.assignees.any(User.id == user.id)))
        .order_by(Task.due_date.asc().nullslast(), Task.priority.desc())
        .limit(8)
        .all()
    )

    recent_activity = (
        ActivityEvent.query.filter(ActivityEvent.workspace_id == workspace.id)
        .order_by(ActivityEvent.created_at.desc())
        .limit(12)
        .all()
    )

    # Progress and overdue counts in two grouped queries (no N+1).
    counts = {
        (row[0], row[1]): row[2]
        for row in db.session.query(Task.project_id, Task.status_category, func.count(Task.id))
        .filter(Task.project_id.in_(project_ids) if project_ids else db.false(), Task.archived_at.is_(None), Task.is_template.is_(False))
        .group_by(Task.project_id, Task.status_category)
        .all()
    }
    project_cards = []
    for project in projects:
        total = sum(v for (pid, _), v in counts.items() if pid == project.id)
        done = counts.get((project.id, "done"), 0)
        project_cards.append({
            "project": project,
            "progress": round(done * 100 / total) if total else 0,
            "total_tasks": total,
            "done_tasks": done,
            "open_tasks": total - done,
            "health": project.health,
        })

    workload = workload_report(workspace, scope)
    return {
        "projects": projects,
        "project_cards": project_cards,
        "project_count": len(projects),
        "active_project_count": sum(1 for p in projects if p.status == "active"),
        "completed_project_count": sum(1 for p in projects if p.status == "completed"),
        "task_count": total_tasks,
        "completed_count": completed_tasks,
        "pending_count": open_tasks,
        "overdue_count": overdue_tasks,
        "completion_rate": round(completed_tasks * 100 / total_tasks, 1) if total_tasks else 0,
        "upcoming": upcoming,
        "my_open": my_open,
        "recent_activity": recent_activity,
        "trend": task_trend(scope, 14),
        "workload": workload["members"][:6],
        "workload_full": workload,
    }


def project_dashboard(project):
    now = utcnow()
    base = Task.query.filter(
        Task.project_id == project.id,
        Task.archived_at.is_(None),
        Task.is_template.is_(False),
    )
    tasks = base.all()
    total = len(tasks)
    done = sum(1 for t in tasks if t.is_done)
    by_status_counts = defaultdict(int)
    by_priority = defaultdict(int)
    for task in tasks:
        by_status_counts[task.status] += 1
        by_priority[task.priority] += 1

    statuses = WorkflowStatus.query.filter_by(workspace_id=project.workspace_id).order_by(WorkflowStatus.position).all()
    by_status = []
    for status in statuses:
        count = by_status_counts.get(status.key, 0)
        by_status.append({
            "key": status.key,
            "name": status.name,
            "color": status.color,
            "count": count,
            "percent": round(count * 100 / total) if total else 0,
        })
    known_keys = {s.key for s in statuses}
    for key, count in by_status_counts.items():
        if key not in known_keys:
            by_status.append({"key": key, "name": key, "color": "#8a8f98", "count": count,
                              "percent": round(count * 100 / total) if total else 0})

    overdue = sorted(
        [t for t in tasks if t.is_overdue],
        key=lambda t: t.due_date,
    )
    upcoming = sorted(
        [t for t in tasks if not t.is_done and t.due_date and now <= t.due_date <= now + timedelta(days=7)],
        key=lambda t: t.due_date,
    )

    contribution = {}
    for task in tasks:
        assignees = list(task.assignees) or ([task.assignee] if task.assignee else [])
        for assignee in assignees:
            if assignee is None:
                continue
            row = contribution.setdefault(assignee.id, {
                "user_id": assignee.id,
                "name": assignee.name,
                "open": 0,
                "done": 0,
                "story_points": 0,
            })
            if task.is_done:
                row["done"] += 1
            else:
                row["open"] += 1
            row["story_points"] += task.story_points or 0

    time_totals = {
        row[0]: float(row[1] or 0)
        for row in db.session.query(TimeEntry.user_id, func.sum(TimeEntry.duration_minutes))
        .filter(TimeEntry.project_id == project.id, TimeEntry.duration_minutes.isnot(None))
        .group_by(TimeEntry.user_id)
        .all()
    }
    for user_id, minutes in time_totals.items():
        row = contribution.get(user_id)
        if row:
            row["logged_hours"] = round(minutes / 60.0, 2)
    contribution_rows = sorted(contribution.values(), key=lambda r: (r["done"] + r["open"]), reverse=True)

    estimate_hours = round(sum(t.estimate_hours or 0 for t in tasks), 1)
    logged_rows = (
        db.session.query(func.coalesce(func.sum(TimeEntry.duration_minutes), 0.0))
        .filter(TimeEntry.project_id == project.id, TimeEntry.duration_minutes.isnot(None))
        .scalar()
    )
    actual_hours = round(float(logged_rows or 0) / 60.0, 2)

    activities = (
        ActivityEvent.query.filter(ActivityEvent.project_id == project.id)
        .order_by(ActivityEvent.created_at.desc())
        .limit(12)
        .all()
    )
    milestones = [
        {
            "milestone": m,
            "progress": m.progress_percent,
            "task_count": len([t for t in m.tasks if t.archived_at is None and not t.is_template]),
            "is_overdue": m.is_overdue,
        }
        for m in project.milestones
    ]
    scope = {"workspace_id": project.workspace_id, "ids": [project.id]}
    return {
        "project": project,
        "total_tasks": total,
        "done_tasks": done,
        "open_tasks": total - done,
        "progress_percent": round(done * 100 / total) if total else 0,
        "overdue_tasks": overdue,
        "overdue_count": len(overdue),
        "upcoming_tasks": upcoming[:10],
        "by_status": by_status,
        "by_priority": [
            {"priority": p, "count": by_priority.get(p, 0),
             "percent": round(by_priority.get(p, 0) * 100 / total) if total else 0}
            for p in ("urgent", "high", "medium", "low")
        ],
        "milestones": milestones,
        "contribution": contribution_rows,
        "estimate_hours": estimate_hours,
        "actual_hours": actual_hours,
        "time_variance_hours": round(actual_hours - estimate_hours, 2),
        "activities": activities,
        "trend": task_trend(scope, 14),
        "health": project.health,
    }


def reports_overview(workspace, user, membership, start, end):
    scope = _scope(workspace, user, membership)
    projects_query = Project.query.filter(Project.workspace_id == workspace.id)
    if scope["ids"] is not None:
        projects_query = projects_query.filter(Project.id.in_(scope["ids"])) if scope["ids"] else projects_query.filter(db.false())
    projects = projects_query.order_by(Project.title).all()
    project_ids = [p.id for p in projects]
    task_base = _task_base(scope)
    now = utcnow()

    done_counts = {}
    total_counts = {}
    if project_ids:
        for pid, category, count in (
            db.session.query(Task.project_id, Task.status_category, func.count(Task.id))
            .filter(Task.project_id.in_(project_ids), Task.archived_at.is_(None), Task.is_template.is_(False))
            .group_by(Task.project_id, Task.status_category)
            .all()
        ):
            total_counts[pid] = total_counts.get(pid, 0) + count
            if category == "done":
                done_counts[pid] = done_counts.get(pid, 0) + count
    overdue_counts = {
        row[0]: row[1]
        for row in task_base.filter(Task.due_date.isnot(None), Task.due_date < now, Task.status_category != "done")
        .with_entities(Task.project_id, func.count(Task.id))
        .group_by(Task.project_id)
        .all()
    }
    project_completion = [
        {
            "project": p,
            "total": total_counts.get(p.id, 0),
            "done": done_counts.get(p.id, 0),
            "open": total_counts.get(p.id, 0) - done_counts.get(p.id, 0),
            "overdue": overdue_counts.get(p.id, 0),
            "progress": round(done_counts.get(p.id, 0) * 100 / total_counts[p.id]) if total_counts.get(p.id) else 0,
            "health": p.health,
        }
        for p in projects
    ]

    # Task completion trends inside the selected range.
    start_dt = start
    end_dt = end + timedelta(days=1)
    created_rows = (
        task_base.with_entities(func.date(Task.created_at), func.count(Task.id))
        .filter(Task.created_at >= start_dt, Task.created_at < end_dt)
        .group_by(func.date(Task.created_at)).all()
    )
    completed_rows = (
        task_base.with_entities(func.date(Task.completed_at), func.count(Task.id))
        .filter(Task.completed_at.isnot(None), Task.completed_at >= start_dt, Task.completed_at < end_dt)
        .group_by(func.date(Task.completed_at)).all()
    )
    created_map = {str(r[0]): r[1] for r in created_rows}
    completed_map = {str(r[0]): r[1] for r in completed_rows}
    trend = []
    day = start
    while day <= end:
        key = day.isoformat()
        trend.append({"date": key, "created": created_map.get(key, 0), "completed": completed_map.get(key, 0)})
        day += timedelta(days=1)

    velocity = []
    sprints_query = Sprint.query.filter(
        Sprint.workspace_id == workspace.id,
        Sprint.status == "completed",
    )
    if scope["ids"] is not None:
        sprints_query = sprints_query.filter(Sprint.project_id.in_(scope["ids"])) if scope["ids"] else sprints_query.filter(db.false())
    for sprint in sprints_query.order_by(Sprint.completed_at.desc()).limit(10).all():
        velocity.append({
            "sprint_id": sprint.id,
            "name": sprint.name,
            "project": sprint.project.title if sprint.project else "",
            "completed_at": sprint.completed_at,
            "completed_points": sprint.completed_points,
            "total_points": sprint.total_points,
            "completed_tasks": len(sprint.completed_tasks),
            "incomplete_tasks": len(sprint.open_tasks),
        })
    velocity.reverse()

    active_sprint = None
    active_query = Sprint.query.filter(Sprint.workspace_id == workspace.id, Sprint.status == "active")
    if scope["ids"] is not None:
        active_query = active_query.filter(Sprint.project_id.in_(scope["ids"])) if scope["ids"] else active_query.filter(db.false())
    active_sprint = active_query.order_by(Sprint.start_date.desc()).first()
    burndown = None
    if active_sprint is not None:
        from services.planning_service import sprint_burndown
        burndown = {"sprint": active_sprint, "series": sprint_burndown(active_sprint)}

    overdue_tasks = (
        task_base.filter(Task.status_category != "done", Task.due_date.isnot(None), Task.due_date < now)
        .order_by(Task.due_date.asc())
        .limit(50)
        .all()
    )
    workload = workload_report(workspace, scope, start, end)
    times = time_report(workspace.id, start, end)
    return {
        "start": start,
        "end": end,
        "project_completion": project_completion,
        "trend": trend,
        "velocity": velocity,
        "active_sprint": active_sprint,
        "burndown": burndown,
        "overdue_tasks": overdue_tasks,
        "workload": workload,
        "time_report": times,
    }
