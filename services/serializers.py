"""JSON serialization helpers for the REST API."""

from utils.parsing import iso


def user_brief(user):
    if user is None:
        return None
    return {"id": user.id, "name": user.name, "email": user.email, "initials": user.initials}


def workspace_to_dict(workspace, membership=None):
    return {
        "id": workspace.id,
        "name": workspace.name,
        "slug": workspace.slug,
        "description": workspace.description,
        "color": workspace.color,
        "owner_id": workspace.owner_id,
        "capacity_hours": workspace.capacity_hours,
        "role": membership.role if membership else None,
        "created_at": iso(workspace.created_at),
    }


def project_to_dict(project, include_stats=True):
    data = {
        "id": project.id,
        "workspace_id": project.workspace_id,
        "name": project.title,
        "key": project.key,
        "description": project.description,
        "status": project.status,
        "priority": project.priority,
        "color": project.color,
        "start_date": iso(project.start_date),
        "deadline": iso(project.deadline),
        "owner": user_brief(project.owner),
        "team_id": project.team_id,
        "is_private": project.is_private,
        "archived_at": iso(project.archived_at),
        "created_at": iso(project.created_at),
        "updated_at": iso(project.updated_at),
    }
    if include_stats:
        data["progress_percent"] = project.progress_percent
        data["health"] = project.health
    return data


def task_to_dict(task, detail=False):
    data = {
        "id": task.id,
        "identifier": task.identifier,
        "workspace_id": task.workspace_id,
        "project_id": task.project_id,
        "title": task.title,
        "description": task.description,
        "status": task.status,
        "status_category": task.status_category,
        "priority": task.priority,
        "start_date": iso(task.start_date),
        "due_date": iso(task.due_date),
        "completed_at": iso(task.completed_at),
        "estimate_hours": task.estimate_hours,
        "actual_hours": task.actual_hours,
        "story_points": task.story_points,
        "assigned_to": task.assigned_to,
        "assignees": [user_brief(a) for a in task.assignees],
        "creator": user_brief(task.creator),
        "reporter": user_brief(task.reporter),
        "parent_id": task.parent_id,
        "milestone_id": task.milestone_id,
        "goal_id": task.goal_id,
        "sprint_id": task.sprint_id,
        "labels": [{"id": l.id, "name": l.name, "color": l.color} for l in task.labels],
        "watchers": [user_brief(w) for w in task.watchers],
        "dependencies": [{"id": d.id, "identifier": d.identifier, "title": d.title, "done": d.is_done} for d in task.dependencies],
        "blocked_by": [{"id": d.id, "identifier": d.identifier, "title": d.title, "done": d.is_done} for d in task.blocked_by],
        "subtask_count": len(task.subtasks),
        "comment_count": len(task.comments),
        "position": task.position,
        "recurrence": task.recurrence,
        "is_done": task.is_done,
        "is_overdue": task.is_overdue,
        "is_blocked": task.is_blocked,
        "archived_at": iso(task.archived_at),
        "created_at": iso(task.created_at),
        "updated_at": iso(task.updated_at),
    }
    if detail:
        data["subtasks"] = [task_to_dict(t) for t in task.subtasks if t.archived_at is None]
        data["comments"] = [comment_to_dict(c) for c in task.comments]
        data["attachments"] = [attachment_to_dict(a) for a in task.attachments]
        data["activities"] = [
            {"id": a.id, "action": a.action, "details": a.details,
             "actor": user_brief(a.actor), "created_at": iso(a.created_at)}
            for a in task.activities[:50]
        ]
        data["custom_fields"] = {str(v.custom_field_id): v.value for v in task.custom_field_values}
        data["time_entries"] = [time_entry_to_dict(e) for e in task.time_entries]
    return data


def comment_to_dict(comment):
    return {
        "id": comment.id,
        "task_id": comment.task_id,
        "body": comment.body,
        "author": user_brief(comment.author),
        "created_at": iso(comment.created_at),
        "edited_at": iso(comment.edited_at),
    }


def attachment_to_dict(attachment):
    return {
        "id": attachment.id,
        "filename": attachment.filename,
        "size_bytes": attachment.size_bytes,
        "content_type": attachment.content_type,
        "task_id": attachment.task_id,
        "project_id": attachment.project_id,
        "uploaded_by": user_brief(attachment.uploader),
        "uploaded_at": iso(attachment.uploaded_at),
        "download_url": f"/attachments/{attachment.id}",
    }


def time_entry_to_dict(entry):
    return {
        "id": entry.id,
        "task_id": entry.task_id,
        "project_id": entry.project_id,
        "user_id": entry.user_id,
        "started_at": iso(entry.started_at),
        "ended_at": iso(entry.ended_at),
        "duration_minutes": round(entry.minutes, 2),
        "note": entry.note,
        "is_running": entry.is_running,
    }


def milestone_to_dict(milestone):
    return {
        "id": milestone.id,
        "project_id": milestone.project_id,
        "title": milestone.title,
        "description": milestone.description,
        "due_date": iso(milestone.due_date),
        "completed_at": iso(milestone.completed_at),
        "progress_percent": milestone.progress_percent,
        "is_overdue": milestone.is_overdue,
    }


def goal_to_dict(goal):
    return {
        "id": goal.id,
        "workspace_id": goal.workspace_id,
        "project_id": goal.project_id,
        "title": goal.title,
        "description": goal.description,
        "owner": user_brief(goal.owner),
        "target_value": goal.target_value,
        "current_value": goal.current_value,
        "unit": goal.unit,
        "due_date": iso(goal.due_date),
        "status": goal.status,
        "progress_percent": goal.progress_percent,
    }


def sprint_to_dict(sprint):
    return {
        "id": sprint.id,
        "project_id": sprint.project_id,
        "name": sprint.name,
        "goal": sprint.goal,
        "start_date": iso(sprint.start_date),
        "end_date": iso(sprint.end_date),
        "status": sprint.status,
        "total_points": sprint.total_points,
        "completed_points": sprint.completed_points,
        "progress_percent": sprint.progress_percent,
        "task_count": len(sprint.active_tasks),
        "completed_at": iso(sprint.completed_at),
    }


def notification_to_dict(item):
    return {
        "id": item.id,
        "title": item.title,
        "message": item.message,
        "category": item.category,
        "url": item.url,
        "is_read": item.is_read,
        "read_at": iso(item.read_at),
        "created_at": iso(item.created_at),
    }
