"""Task domain logic: creation, updates, transitions, dependencies, comments, mentions."""

import calendar
import re
from datetime import timedelta

from sqlalchemy import case, or_, func

from database import db
from models.base import utcnow
from models.task import (
    CustomField,
    CustomFieldValue,
    Label,
    Task,
    TaskActivity,
    TaskComment,
    RECURRENCE_OPTIONS,
    TASK_PRIORITIES,
)
from models.user import User
from services.audit import log_activity, log_audit
from services.notification_service import notify, notify_many
from services.workflow_service import (
    allowed_transition_keys,
    can_transition,
    initial_status,
    workspace_statuses,
)
from utils.parsing import (
    clean_text,
    parse_date,
    parse_due_datetime,
    parse_start_datetime,
    to_float,
    to_int,
    valid_color,
)

PRIORITY_CASE = case(
    (Task.priority == "urgent", 0),
    (Task.priority == "high", 1),
    (Task.priority == "medium", 2),
    else_=3,
)


class TaskError(ValueError):
    """Domain validation error with a user-readable message."""


def workspace_member_ids(workspace_id):
    from models.workspace import WorkspaceMembership

    return {
        row[0]
        for row in db.session.query(WorkspaceMembership.user_id)
        .filter(WorkspaceMembership.workspace_id == workspace_id)
        .all()
    }


def _status_by_key(workspace_id, key):
    return next((s for s in workspace_statuses(workspace_id) if s.key == key), None)


def _resolve_status(workspace_id, key):
    statuses = workspace_statuses(workspace_id)
    if key:
        found = next((s for s in statuses if s.key == key), None)
        if found is None:
            raise TaskError("Unknown workflow status.")
        return found
    for status in statuses:
        if status.is_initial:
            return status
    return statuses[0] if statuses else None


def generate_identifier(project):
    project.task_counter = (project.task_counter or 0) + 1
    db.session.flush()
    return f"{project.key}-{project.task_counter}"


def resolve_labels(workspace_id, values):
    labels = []
    if not values:
        return labels
    if isinstance(values, str):
        values = [v for v in values.split(",") if v.strip()]
    for value in values:
        if isinstance(value, dict):
            name = clean_text(value.get("name"))
        else:
            name = clean_text(value)
        if not name:
            continue
        label = Label.query.filter(
            Label.workspace_id == workspace_id, func.lower(Label.name) == name.lower()
        ).first()
        if label is None:
            palette = ["#5b7fa6", "#2f6f5e", "#c08a2e", "#8a5a7a", "#6b6f8a", "#a25b4a"]
            label = Label(
                workspace_id=workspace_id,
                name=name[:50],
                color=valid_color(value.get("color") if isinstance(value, dict) else None, palette[len(name) % len(palette)]),
            )
            db.session.add(label)
            db.session.flush()
        if label not in labels:
            labels.append(label)
    return labels


def _sync_assignees(task, user_ids, workspace_id):
    valid_ids = workspace_member_ids(workspace_id)
    users = []
    for raw in user_ids or []:
        uid = to_int(raw)
        if uid and uid in valid_ids and uid not in [u.id for u in users]:
            users.append(db.session.get(User, uid))
    users = [u for u in users if u is not None]
    task.assignees = users
    task.assigned_to = users[0].id if users else None
    return users


def _apply_custom_fields(task, values):
    if not isinstance(values, dict):
        return
    fields = {
        f.id: f
        for f in CustomField.query.filter_by(workspace_id=task.workspace_id).all()
    }
    for raw_id, raw_value in values.items():
        field = fields.get(to_int(raw_id))
        if field is None:
            continue
        if field.project_id and field.project_id != task.project_id:
            continue
        value = clean_text(raw_value, 2000)
        existing = CustomFieldValue.query.filter_by(custom_field_id=field.id, task_id=task.id).first()
        if value == "":
            if existing:
                db.session.delete(existing)
            continue
        if field.field_type == "number" and value:
            try:
                value = str(float(value))
            except ValueError:
                raise TaskError(f"Field '{field.name}' expects a number.")
        elif field.field_type == "date" and value:
            value = parse_date(value).isoformat()
        elif field.field_type == "select" and value and value not in field.option_list:
            raise TaskError(f"Field '{field.name}' expects one of: {', '.join(field.option_list)}.")
        if existing:
            existing.value = value
        else:
            db.session.add(CustomFieldValue(custom_field_id=field.id, task_id=task.id, value=value))


def _validate_relations(task, data, project):
    if "milestone_id" in data:
        milestone_id = to_int(data.get("milestone_id"))
        if milestone_id:
            milestone = db.session.get(__import__("models.project", fromlist=["Milestone"]).Milestone, milestone_id)
            if milestone is None or milestone.project_id != project.id:
                raise TaskError("Milestone does not belong to this project.")
            task.milestone_id = milestone_id
        else:
            task.milestone_id = None
    if "goal_id" in data:
        goal_id = to_int(data.get("goal_id"))
        if goal_id:
            from models.project import Goal
            goal = db.session.get(Goal, goal_id)
            if goal is None or goal.workspace_id != task.workspace_id:
                raise TaskError("Goal does not belong to this workspace.")
            task.goal_id = goal_id
        else:
            task.goal_id = None
    if "sprint_id" in data:
        sprint_id = to_int(data.get("sprint_id"))
        from models.agile import Sprint
        if sprint_id:
            sprint = db.session.get(Sprint, sprint_id)
            if sprint is None or sprint.project_id != project.id:
                raise TaskError("Sprint does not belong to this project.")
            task.sprint_id = sprint_id
        else:
            task.sprint_id = None
    if "parent_id" in data:
        parent_id = to_int(data.get("parent_id"))
        if parent_id:
            parent = db.session.get(Task, parent_id)
            if parent is None or parent.workspace_id != task.workspace_id:
                raise TaskError("Parent task does not belong to this workspace.")
            if parent.id == task.id:
                raise TaskError("A task cannot be its own parent.")
            if task.id and parent.id in [t.id for t in all_subtasks(task)]:
                raise TaskError("Subtasks cannot become the parent task.")
            task.parent_id = parent_id
        else:
            task.parent_id = None


def all_subtasks(task):
    found = []
    stack = list(task.subtasks)
    while stack:
        current = stack.pop()
        if current.id in [t.id for t in found]:
            continue
        found.append(current)
        stack.extend(current.subtasks)
    return found


def create_task(workspace, project, data, actor, commit=True, notify_assignees=True):
    if project.workspace_id != workspace.id:
        raise TaskError("Project does not belong to this workspace.")
    title = clean_text(data.get("title"), 200)
    if not title:
        raise TaskError("Title is required.")
    priority = clean_text(data.get("priority"), 20).lower() or "medium"
    if priority not in TASK_PRIORITIES:
        raise TaskError("Invalid priority.")
    status = _resolve_status(workspace.id, clean_text(data.get("status")) or None)
    if status is None:
        raise TaskError("Workspace workflow has no statuses.")

    recurrence = clean_text(data.get("recurrence"), 20).lower() or "none"
    if recurrence not in RECURRENCE_OPTIONS:
        raise TaskError("Invalid recurrence option.")

    task = Task(
        workspace_id=workspace.id,
        project_id=project.id,
        title=title,
        description=clean_text(data.get("description"), 20000) or None,
        status=status.key,
        status_category=status.category,
        priority=priority,
        estimate_hours=to_float(data.get("estimate_hours")),
        story_points=to_int(data.get("story_points")),
        start_date=parse_start_datetime(data.get("start_date")),
        due_date=parse_due_datetime(data.get("due_date")),
        recurrence=recurrence,
        recurrence_until=parse_date(data.get("recurrence_until")),
        created_by=actor.id,
        reporter_id=to_int(data.get("reporter_id"), actor.id),
    )
    if task.estimate_hours is not None and task.estimate_hours < 0:
        raise TaskError("Estimate must be zero or more.")
    _validate_relations(task, data, project)
    task.position = to_float(data.get("position"))
    if task.position is None:
        max_pos = (
            db.session.query(func.max(Task.position))
            .filter(Task.project_id == project.id, Task.status == status.key)
            .scalar()
        )
        task.position = (max_pos or 0.0) + 1.0

    # Parent must live in the same project.
    if task.parent_id:
        parent = db.session.get(Task, task.parent_id)
        if parent and parent.project_id != project.id:
            raise TaskError("Parent task must be in the same project.")

    db.session.add(task)
    task.identifier = generate_identifier(project)
    db.session.flush()

    assignee_ids = data.get("assignees")
    if assignee_ids is None and data.get("assigned_to") not in (None, ""):
        assignee_ids = [data.get("assigned_to")]
    assignees = _sync_assignees(task, assignee_ids or [], workspace.id)

    task.labels = resolve_labels(workspace.id, data.get("labels"))
    _apply_custom_fields(task, data.get("custom_fields"))

    watcher_ids = {actor.id} | {u.id for u in assignees}
    for raw in data.get("watchers") or []:
        uid = to_int(raw)
        if uid:
            watcher_ids.add(uid)
    valid = workspace_member_ids(workspace.id)
    task.watchers = [db.session.get(User, uid) for uid in watcher_ids if uid in valid and db.session.get(User, uid)]

    db.session.add(TaskActivity(task_id=task.id, actor_id=actor.id, action="created", details=f"Created in {status.name}"))
    log_audit(workspace.id, actor.id, "task", task.id, "task.create", f"{task.identifier}: {task.title}")
    log_activity(workspace.id, project.id, task.id, actor.id, "task.created", f"{actor.name} created {task.identifier}: {task.title}")

    if notify_assignees:
        for user in assignees:
            notify(
                user.id,
                f"Assigned: {task.title}",
                f"{actor.name} assigned you {task.identifier} in {project.title}.",
                category="assignment",
                url=f"/projects/{project.id}/board?task={task.id}",
                workspace_id=workspace.id,
                actor_id=actor.id,
                source_type="task",
                source_id=task.id,
            )
    if commit:
        db.session.commit()
    return task


def update_task(task, data, actor, commit=True):
    project = task.project
    workspace = task.workspace
    changes = []

    if "title" in data:
        title = clean_text(data.get("title"), 200)
        if not title:
            raise TaskError("Title is required.")
        if title != task.title:
            task.title = title
            changes.append("title")
    if "description" in data:
        description = clean_text(data.get("description"), 20000) or None
        if description != task.description:
            task.description = description
            changes.append("description")
    if "priority" in data:
        priority = clean_text(data.get("priority"), 20).lower()
        if priority and priority != task.priority:
            if priority not in TASK_PRIORITIES:
                raise TaskError("Invalid priority.")
            task.priority = priority
            changes.append("priority")
    if "estimate_hours" in data:
        estimate = to_float(data.get("estimate_hours"))
        if estimate is not None and estimate < 0:
            raise TaskError("Estimate must be zero or more.")
        task.estimate_hours = estimate
        changes.append("estimate")
    if "story_points" in data:
        task.story_points = to_int(data.get("story_points"))
        changes.append("story points")
    if "start_date" in data:
        task.start_date = parse_start_datetime(data.get("start_date"))
        changes.append("start date")
    if "due_date" in data:
        task.due_date = parse_due_datetime(data.get("due_date"))
        changes.append("due date")
    if "recurrence" in data:
        recurrence = clean_text(data.get("recurrence"), 20).lower() or "none"
        if recurrence not in RECURRENCE_OPTIONS:
            raise TaskError("Invalid recurrence option.")
        task.recurrence = recurrence
        changes.append("recurrence")
    if "recurrence_until" in data:
        task.recurrence_until = parse_date(data.get("recurrence_until"))
    if "position" in data and data.get("position") is not None:
        task.position = to_float(data.get("position"), task.position)

    _validate_relations(task, data, project)
    if task.parent_id and task.parent_id == task.id:
        raise TaskError("A task cannot be its own parent.")

    if "labels" in data:
        task.labels = resolve_labels(workspace.id, data.get("labels"))
        changes.append("labels")
    if "assignees" in data or "assigned_to" in data:
        raw = data.get("assignees")
        if raw is None and "assigned_to" in data:
            raw = [data.get("assigned_to")] if data.get("assigned_to") not in (None, "") else []
        old_ids = {a.id for a in task.assignees} | ({task.assigned_to} if task.assigned_to else set())
        assignees = _sync_assignees(task, raw or [], workspace.id)
        new_ids = {a.id for a in assignees}
        changes.append("assignees")
        for user in assignees:
            task.watchers = list(task.watchers) + ([user] if user not in task.watchers else [])
        for user_id in new_ids - old_ids:
            notify(
                user_id,
                f"Assigned: {task.title}",
                f"{actor.name} assigned you {task.identifier}.",
                category="assignment",
                url=f"/projects/{project.id}/board?task={task.id}",
                workspace_id=workspace.id,
                actor_id=actor.id,
                source_type="task",
                source_id=task.id,
            )
        removed = old_ids - new_ids
        for user_id in removed:
            notify(
                user_id,
                f"Unassigned: {task.title}",
                f"{actor.name} removed you from {task.identifier}.",
                category="assignment",
                url=f"/projects/{project.id}/board?task={task.id}",
                workspace_id=workspace.id,
                actor_id=actor.id,
                source_type="task",
                source_id=task.id,
            )
    if "custom_fields" in data:
        _apply_custom_fields(task, data.get("custom_fields"))
        changes.append("custom fields")

    spawned = None
    if "status" in data and data.get("status") and data.get("status") != task.status:
        spawned = transition_task(task, actor, data.get("status"), commit=False)

    if changes:
        db.session.add(TaskActivity(task_id=task.id, actor_id=actor.id, action="updated", details="Changed " + ", ".join(changes)))
        log_audit(workspace.id, actor.id, "task", task.id, "task.update", f"{task.identifier}: {', '.join(changes)}")
        log_activity(workspace.id, project.id, task.id, actor.id, "task.updated", f"{actor.name} updated {task.identifier} ({', '.join(changes)})")
    if commit:
        db.session.commit()
    return spawned


def _apply_transition(task, target, actor):
    previous = task.status
    previous_name = previous
    statuses = {s.key: s for s in workspace_statuses(task.workspace_id)}
    if previous in statuses:
        previous_name = statuses[previous].name
    task.status = target.key
    task.status_category = target.category
    if target.category == "in_progress" and not task.start_date:
        task.start_date = utcnow()
    if target.is_final:
        task.completed_at = task.completed_at or utcnow()
    else:
        task.completed_at = None

    details = f"{previous_name} -> {target.name}"
    db.session.add(TaskActivity(task_id=task.id, actor_id=actor.id, action="status_changed", details=details))
    log_audit(task.workspace_id, actor.id, "task", task.id, "task.transition", details)
    log_activity(
        task.workspace_id, task.project_id, task.id, actor.id, "task.status_changed",
        f"{actor.name} moved {task.identifier} from {previous_name} to {target.name}",
    )
    recipients = {w.id for w in task.watchers} | {a.id for a in task.assignees}
    if task.assigned_to:
        recipients.add(task.assigned_to)
    notify_many(
        recipients,
        f"Status changed: {task.title}",
        f"{actor.name} moved {task.identifier} from {previous_name} to {target.name}.",
        category="status",
        url=f"/projects/{task.project_id}/board?task={task.id}",
        workspace_id=task.workspace_id,
        actor_id=actor.id,
        source_type="task",
        source_id=task.id,
    )
    spawned = None
    if target.is_final and task.recurrence and task.recurrence != "none":
        spawned = spawn_recurrence(task, actor)
    return spawned


def transition_task(task, actor, target_key, commit=True):
    statuses = workspace_statuses(task.workspace_id)
    target = next((s for s in statuses if s.key == target_key), None)
    if target is None:
        raise TaskError("Unknown workflow status.")
    if target.key == task.status:
        return None
    if target.is_final and task.is_blocked:
        blockers = ", ".join(d.identifier or str(d.id) for d in task.dependencies if not d.is_done)
        raise TaskError(f"This task is blocked by: {blockers}.")
    if target.is_final and any((not st.is_done and not st.archived_at) for st in task.subtasks):
        raise TaskError("Complete all subtasks before completing this task.")
    if target.key not in allowed_transition_keys(task.workspace_id, task, statuses):
        raise TaskError("This status transition is not allowed by the workspace workflow.")
    spawned = _apply_transition(task, target, actor)
    if commit:
        db.session.commit()
    return spawned


def add_dependency(task, depends_on, actor):
    if depends_on is None or depends_on.id == task.id:
        raise TaskError("A task cannot depend on itself.")
    if depends_on.workspace_id != task.workspace_id:
        raise TaskError("Dependencies must be in the same workspace.")
    if depends_on in task.dependencies:
        return False
    # Adding task -> depends_on creates a cycle if depends_on already depends (transitively) on task.
    seen = set()
    stack = [depends_on]
    while stack:
        current = stack.pop()
        if current.id == task.id:
            raise TaskError("This dependency would create a circular dependency.")
        if current.id in seen:
            continue
        seen.add(current.id)
        stack.extend(current.dependencies)
    task.dependencies.append(depends_on)
    db.session.add(TaskActivity(task_id=task.id, actor_id=actor.id, action="dependency_added",
                                details=f"Depends on {depends_on.identifier or depends_on.id}"))
    log_audit(task.workspace_id, actor.id, "task", task.id, "task.dependency.add",
              f"{task.identifier} depends on {depends_on.identifier}")
    if actor.id not in {u.id for u in depends_on.watchers}:
        depends_on.watchers.append(actor)
    recipient_ids = ({w.id for w in depends_on.watchers} | {a.id for a in depends_on.assignees}) - {actor.id}
    notify_many(
        recipient_ids,
        f"New dependent task: {depends_on.title}",
        f"{task.identifier} now depends on {depends_on.identifier}.",
        category="dependency",
        url=f"/projects/{task.project_id}/board?task={task.id}",
        workspace_id=task.workspace_id,
        actor_id=actor.id,
        source_type="task",
        source_id=task.id,
    )
    return True


def remove_dependency(task, depends_on_id, actor):
    dependency = next((d for d in task.dependencies if d.id == depends_on_id), None)
    if dependency is None:
        return False
    task.dependencies.remove(dependency)
    db.session.add(TaskActivity(task_id=task.id, actor_id=actor.id, action="dependency_removed",
                                details=f"Removed dependency on {dependency.identifier or dependency.id}"))
    return True


EMAIL_MENTION_RE = re.compile(r"@([A-Za-z0-9_.+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})")
NAME_MENTION_RE = re.compile(r"(?<![\w@])@([A-Za-z][A-Za-z0-9_.-]{1,30})")


def parse_mentions(body, workspace):
    if not body:
        return []
    members = []
    for membership in workspace.memberships:
        if membership.user is not None:
            members.append(membership.user)
    found = {}
    for email in EMAIL_MENTION_RE.findall(body):
        for user in members:
            if user.email.lower() == email.lower():
                found[user.id] = user
    for token in NAME_MENTION_RE.findall(body):
        lowered = token.lower()
        matches = [
            user for user in members
            if user.name and (user.name.lower() == lowered or user.name.split()[0].lower() == lowered)
        ]
        if len(matches) == 1:
            found[matches[0].id] = matches[0]
    return list(found.values())


def add_comment(task, actor, body, commit=True):
    body = clean_text(body, 10000)
    if not body:
        raise TaskError("Comment cannot be empty.")
    comment = TaskComment(task_id=task.id, author_id=actor.id, body=body)
    db.session.add(comment)
    db.session.flush()
    db.session.add(TaskActivity(task_id=task.id, actor_id=actor.id, action="comment_added", details=body[:160]))
    log_audit(task.workspace_id, actor.id, "task", task.id, "task.comment", body[:200])
    log_activity(task.workspace_id, task.project_id, task.id, actor.id, "task.commented",
                 f"{actor.name} commented on {task.identifier}")

    mentioned = parse_mentions(body, task.workspace)
    mentioned_ids = {u.id for u in mentioned}
    recipients = {w.id for w in task.watchers} | {a.id for a in task.assignees}
    if task.assigned_to:
        recipients.add(task.assigned_to)
    for user in mentioned:
        notify(
            user.id,
            f"{actor.name} mentioned you in {task.identifier}",
            body[:400],
            category="mention",
            url=f"/projects/{task.project_id}/board?task={task.id}",
            workspace_id=task.workspace_id,
            actor_id=actor.id,
            source_type="task",
            source_id=task.id,
        )
    other_ids = (recipients - mentioned_ids) - {actor.id}
    notify_many(
        other_ids,
        f"New comment on {task.title}",
        f"{actor.name}: {body[:300]}",
        category="comment",
        url=f"/projects/{task.project_id}/board?task={task.id}",
        workspace_id=task.workspace_id,
        actor_id=actor.id,
        source_type="task",
        source_id=task.id,
    )
    if actor.id not in {w.id for w in task.watchers}:
        task.watchers.append(actor)
    if commit:
        db.session.commit()
    return comment


def update_comment(comment, actor, body):
    body = clean_text(body, 10000)
    if not body:
        raise TaskError("Comment cannot be empty.")
    comment.body = body
    comment.edited_at = utcnow()
    log_audit(comment.task.workspace_id, actor.id, "comment", comment.id, "comment.update", body[:160])


def delete_comment(comment, actor):
    task = comment.task
    log_audit(task.workspace_id, actor.id, "comment", comment.id, "comment.delete", comment.body[:160])
    db.session.delete(comment)


def duplicate_task(task, actor, commit=True):
    data = {
        "title": f"{task.title} (copy)",
        "description": task.description,
        "priority": task.priority,
        "estimate_hours": task.estimate_hours,
        "story_points": task.story_points,
        "start_date": task.start_date,
        "due_date": task.due_date,
        "recurrence": "none",
        "milestone_id": task.milestone_id,
        "goal_id": task.goal_id,
        "assignees": [a.id for a in task.assignees] or ([task.assigned_to] if task.assigned_to else []),
        "labels": [l.name for l in task.labels],
    }
    copy = create_task(task.workspace, task.project, data, actor, commit=False, notify_assignees=False)
    db.session.add(TaskActivity(task_id=copy.id, actor_id=actor.id, action="duplicated", details=f"Duplicated from {task.identifier}"))
    db.session.add(TaskActivity(task_id=task.id, actor_id=actor.id, action="duplicated", details=f"Duplicated as {copy.identifier}"))
    if commit:
        db.session.commit()
    return copy


def set_archived(task, actor, archived=True, commit=True):
    task.archived_at = utcnow() if archived else None
    db.session.add(TaskActivity(task_id=task.id, actor_id=actor.id, action="archived" if archived else "restored"))
    log_audit(task.workspace_id, actor.id, "task", task.id, "task.archive" if archived else "task.restore", task.identifier)
    log_activity(task.workspace_id, task.project_id, task.id, actor.id,
                 "task.archived" if archived else "task.restored",
                 f"{actor.name} {'archived' if archived else 'restored'} {task.identifier}")
    if commit:
        db.session.commit()


def delete_task(task, actor, commit=True):
    log_audit(task.workspace_id, actor.id, "task", task.id, "task.delete", f"{task.identifier}: {task.title}")
    log_activity(task.workspace_id, task.project_id, None, actor.id, "task.deleted", f"{actor.name} deleted {task.identifier}")
    db.session.delete(task)
    if commit:
        db.session.commit()


def _add_months(dt, months=1):
    month = dt.month - 1 + months
    year = dt.year + month // 12
    month = month % 12 + 1
    day = min(dt.day, calendar.monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


def spawn_recurrence(task, actor):
    base = task.due_date or utcnow()
    if task.recurrence == "daily":
        next_due = base + timedelta(days=1)
    elif task.recurrence == "weekly":
        next_due = base + timedelta(days=7)
    elif task.recurrence == "monthly":
        next_due = _add_months(base, 1)
    else:
        return None
    if task.recurrence_until and next_due.date() > task.recurrence_until:
        return None
    initial = initial_status(task.workspace)
    new_task = Task(
        workspace_id=task.workspace_id,
        project_id=task.project_id,
        title=task.title,
        description=task.description,
        status=initial.key if initial else task.status,
        status_category=initial.category if initial else task.status_category,
        priority=task.priority,
        estimate_hours=task.estimate_hours,
        story_points=task.story_points,
        due_date=next_due,
        recurrence=task.recurrence,
        recurrence_until=task.recurrence_until,
        milestone_id=task.milestone_id,
        goal_id=task.goal_id,
        created_by=actor.id,
        reporter_id=task.reporter_id or actor.id,
        position=(task.position or 0) + 1,
    )
    db.session.add(new_task)
    new_task.identifier = generate_identifier(task.project)
    db.session.flush()
    new_task.assignees = list(task.assignees)
    new_task.assigned_to = task.assigned_to
    new_task.labels = list(task.labels)
    new_task.watchers = list({*task.watchers, actor})
    db.session.add(TaskActivity(task_id=new_task.id, actor_id=actor.id, action="created",
                                details=f"Recurring copy of {task.identifier}"))
    log_activity(task.workspace_id, task.project_id, new_task.id, actor.id, "task.recurring_created",
                 f"{actor.name} completed {task.identifier}; created next occurrence {new_task.identifier}")
    notify_many(
        {a.id for a in new_task.assignees},
        f"Recurring task created: {new_task.title}",
        f"Next occurrence {new_task.identifier} is due {next_due.strftime('%d %b %Y')}.",
        category="assignment",
        url=f"/projects/{task.project_id}/board?task={new_task.id}",
        workspace_id=task.workspace_id,
        actor_id=actor.id,
        source_type="task",
        source_id=new_task.id,
    )
    return new_task


def query_tasks(workspace_id, filters=None, accessible_project_ids=None):
    filters = filters or {}
    query = Task.query.filter(
        Task.workspace_id == workspace_id,
        Task.is_template.is_(False),
    )
    if accessible_project_ids is not None:
        ids = list(accessible_project_ids)
        if not ids:
            return query.filter(db.false())
        query = query.filter(Task.project_id.in_(ids))

    archived = clean_text(filters.get("archived")).lower()
    if archived in ("1", "true", "yes", "only"):
        query = query.filter(Task.archived_at.isnot(None))
    elif archived not in ("all", "include"):
        query = query.filter(Task.archived_at.is_(None))

    term = clean_text(filters.get("q"))
    if term:
        pattern = f"%{term}%"
        query = query.filter(or_(Task.title.ilike(pattern), Task.description.ilike(pattern), Task.identifier.ilike(pattern)))

    status = clean_text(filters.get("status"))
    if status:
        query = query.filter(Task.status == status)
    category = clean_text(filters.get("category"))
    if category in ("done", "open"):
        if category == "done":
            query = query.filter(Task.status_category == "done")
        else:
            query = query.filter(Task.status_category != "done")

    priority = clean_text(filters.get("priority"))
    if priority:
        query = query.filter(Task.priority == priority)

    project_id = to_int(filters.get("project_id"))
    if project_id:
        query = query.filter(Task.project_id == project_id)

    assignee_id = to_int(filters.get("assignee_id"))
    if assignee_id:
        query = query.filter(
            or_(
                Task.assigned_to == assignee_id,
                Task.assignees.any(User.id == assignee_id),
            )
        )

    label_id = to_int(filters.get("label_id"))
    if label_id:
        query = query.filter(Task.labels.any(Label.id == label_id))

    milestone_id = to_int(filters.get("milestone_id"))
    if milestone_id:
        query = query.filter(Task.milestone_id == milestone_id)

    goal_id = to_int(filters.get("goal_id"))
    if goal_id:
        query = query.filter(Task.goal_id == goal_id)

    sprint_id = to_int(filters.get("sprint_id"))
    if sprint_id:
        query = query.filter(Task.sprint_id == sprint_id)
    if clean_text(filters.get("backlog")).lower() in ("1", "true", "yes"):
        query = query.filter(Task.sprint_id.is_(None))

    parent_id = to_int(filters.get("parent_id"))
    if parent_id:
        query = query.filter(Task.parent_id == parent_id)
    if clean_text(filters.get("top_level")).lower() in ("1", "true", "yes"):
        query = query.filter(Task.parent_id.is_(None))

    created_by = to_int(filters.get("created_by"))
    if created_by:
        query = query.filter(Task.created_by == created_by)

    watcher_id = to_int(filters.get("watcher_id"))
    if watcher_id:
        query = query.filter(Task.watchers.any(User.id == watcher_id))

    now = utcnow()
    if clean_text(filters.get("overdue")).lower() in ("1", "true", "yes"):
        query = query.filter(
            Task.status_category != "done",
            Task.due_date.isnot(None),
            Task.due_date < now,
        )
    due_before = parse_date(filters.get("due_before")) if filters.get("due_before") else None
    if due_before:
        query = query.filter(Task.due_date.isnot(None), Task.due_date <= parse_due_datetime(due_before))
    due_after = parse_date(filters.get("due_after")) if filters.get("due_after") else None
    if due_after:
        query = query.filter(Task.due_date.isnot(None), Task.due_date >= parse_start_datetime(due_after))
    if filters.get("upcoming_days") is not None and str(filters.get("upcoming_days")) != "":
        days = to_int(filters.get("upcoming_days"), 7)
        query = query.filter(
            Task.status_category != "done",
            Task.due_date.isnot(None),
            Task.due_date >= now,
            Task.due_date <= now + timedelta(days=days),
        )

    sort_by = clean_text(filters.get("sort_by")) or "position"
    direction = clean_text(filters.get("order")).lower() == "asc"
    if sort_by == "priority":
        query = query.order_by(PRIORITY_CASE.asc() if direction else PRIORITY_CASE.desc())
    elif sort_by == "due_date":
        query = query.order_by(Task.due_date.asc() if direction else Task.due_date.desc())
    elif sort_by == "title":
        query = query.order_by(Task.title.asc() if direction else Task.title.desc())
    elif sort_by == "created_at":
        query = query.order_by(Task.created_at.asc() if direction else Task.created_at.desc())
    elif sort_by == "identifier":
        query = query.order_by(Task.identifier.asc() if direction else Task.identifier.desc())
    elif sort_by == "updated_at":
        query = query.order_by(Task.updated_at.asc() if direction else Task.updated_at.desc())
    else:
        query = query.order_by(Task.position.asc(), Task.id.asc())
    return query
