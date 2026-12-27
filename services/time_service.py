"""Time tracking: timers, manual entries, and reports."""

from datetime import datetime, time, timedelta

from sqlalchemy import func

from database import db
from models.agile import TimeEntry
from models.base import utcnow
from models.task import Task
from models.user import User
from services.audit import log_activity, log_audit
from utils.parsing import clean_text, parse_date, to_float, to_int


class TimeError(ValueError):
    pass


def running_entry(user_id, workspace_id):
    return TimeEntry.query.filter_by(user_id=user_id, workspace_id=workspace_id, ended_at=None).order_by(TimeEntry.id.desc()).first()


def start_timer(user, workspace, task=None, note=None):
    existing = running_entry(user.id, workspace.id)
    if existing is not None:
        if task is not None and existing.task_id == task.id:
            return existing
        stop_timer(user, workspace)
    if task is not None and task.workspace_id != workspace.id:
        raise TimeError("Task does not belong to this workspace.")
    entry = TimeEntry(
        workspace_id=workspace.id,
        project_id=task.project_id if task else None,
        task_id=task.id if task else None,
        user_id=user.id,
        started_at=utcnow(),
        note=clean_text(note, 255) or None,
    )
    db.session.add(entry)
    db.session.commit()
    return entry


def stop_timer(user, workspace):
    entry = running_entry(user.id, workspace.id)
    if entry is None:
        raise TimeError("No timer is running.")
    now = utcnow()
    entry.ended_at = now
    entry.duration_minutes = max(0.0, (now - entry.started_at).total_seconds() / 60.0)
    if entry.task_id:
        log_activity(workspace.id, entry.project_id, entry.task_id, user.id, "time.logged",
                     f"{user.name} logged {entry.hours}h on task")
    db.session.commit()
    return entry


def _duration_minutes(data):
    minutes = to_float(data.get("duration_minutes"))
    hours = to_float(data.get("hours"))
    if minutes is None and hours is not None:
        minutes = hours * 60.0
    if minutes is None or minutes <= 0:
        raise TimeError("Enter a duration greater than zero.")
    if minutes > 24 * 60:
        raise TimeError("A single time entry cannot exceed 24 hours.")
    return round(minutes, 2)


def add_manual_entry(user, workspace, data, actor=None):
    actor = actor or user
    task = None
    task_id = to_int(data.get("task_id"))
    if task_id:
        task = db.session.get(Task, task_id)
        if task is None or task.workspace_id != workspace.id:
            raise TimeError("Task does not belong to this workspace.")
    try:
        work_date = parse_date(data.get("work_date")) or utcnow().date()
    except ValueError as exc:
        raise TimeError(str(exc))
    minutes = _duration_minutes(data)
    started = datetime.combine(work_date, time(9, 0))
    entry = TimeEntry(
        workspace_id=workspace.id,
        project_id=task.project_id if task else to_int(data.get("project_id")),
        task_id=task.id if task else None,
        user_id=user.id,
        started_at=started,
        ended_at=started + timedelta(minutes=minutes),
        duration_minutes=minutes,
        note=clean_text(data.get("note"), 255) or None,
    )
    if entry.project_id:
        from models.project import Project
        project = db.session.get(Project, entry.project_id)
        if project is None or project.workspace_id != workspace.id:
            raise TimeError("Project does not belong to this workspace.")
    db.session.add(entry)
    log_audit(workspace.id, actor.id, "time_entry", None, "time.create",
              f"user {user.id} task {entry.task_id} {round(minutes / 60, 2)}h")
    db.session.commit()
    return entry


def update_entry(entry, data, actor):
    minutes = _duration_minutes(data)
    entry.duration_minutes = minutes
    if entry.started_at is not None:
        entry.ended_at = entry.started_at + timedelta(minutes=minutes)
    if "note" in data:
        entry.note = clean_text(data.get("note"), 255) or None
    log_audit(entry.workspace_id, actor.id, "time_entry", entry.id, "time.update", f"{round(minutes / 60, 2)}h")
    db.session.commit()
    return entry


def delete_entry(entry, actor):
    workspace_id = entry.workspace_id
    log_audit(workspace_id, actor.id, "time_entry", entry.id, "time.delete", f"user {entry.user_id}")
    db.session.delete(entry)
    db.session.commit()


def entry_belongs_to_workspace(entry, workspace):
    return entry.workspace_id == workspace.id


def time_entries_query(workspace_id, start=None, end=None, user_id=None, project_id=None, task_id=None):
    query = TimeEntry.query.filter(TimeEntry.workspace_id == workspace_id)
    if start:
        query = query.filter(TimeEntry.started_at >= datetime.combine(start, time(0, 0)))
    if end:
        query = query.filter(TimeEntry.started_at <= datetime.combine(end, time(23, 59, 59)))
    if user_id:
        query = query.filter(TimeEntry.user_id == user_id)
    if project_id:
        query = query.filter(TimeEntry.project_id == project_id)
    if task_id:
        query = query.filter(TimeEntry.task_id == task_id)
    return query


def time_report(workspace_id, start, end, user_id=None, project_id=None):
    from models.project import Project
    entries = time_entries_query(workspace_id, start, end, user_id, project_id).all()
    total_minutes = sum(e.minutes for e in entries)
    by_user = {}
    by_project = {}
    by_day = {}
    for entry in entries:
        minutes = entry.minutes
        user = entry.user
        name = user.name if user else "Unknown"
        by_user.setdefault(entry.user_id, {"user_id": entry.user_id, "name": name, "minutes": 0.0})["minutes"] += minutes
        project_name = entry.project.title if entry.project else "No project"
        by_project.setdefault(entry.project_id, {"project_id": entry.project_id, "name": project_name, "minutes": 0.0})["minutes"] += minutes
        day_key = entry.started_at.date().isoformat()
        by_day[day_key] = by_day.get(day_key, 0.0) + minutes
    return {
        "start": start,
        "end": end,
        "total_hours": round(total_minutes / 60, 2),
        "entries": sorted(entries, key=lambda e: e.started_at, reverse=True),
        "by_user": sorted(
            [{"user_id": v["user_id"], "name": v["name"], "hours": round(v["minutes"] / 60, 2)} for v in by_user.values()],
            key=lambda r: r["hours"], reverse=True,
        ),
        "by_project": sorted(
            [{"project_id": v["project_id"], "name": v["name"], "hours": round(v["minutes"] / 60, 2)} for v in by_project.values()],
            key=lambda r: r["hours"], reverse=True,
        ),
        "by_day": [{"date": d, "hours": round(m / 60, 2)} for d, m in sorted(by_day.items())],
    }
