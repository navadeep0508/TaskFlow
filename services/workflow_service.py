"""Workspace workflow configuration (statuses and allowed transitions)."""

from database import db
from models.task import DEFAULT_WORKFLOW, STATUS_CATEGORIES, Task, WorkflowStatus, WorkflowTransition


def ensure_default_workflow(workspace, commit=True):
    existing = {s.key: s for s in WorkflowStatus.query.filter_by(workspace_id=workspace.id).all()}
    created = []
    for item in DEFAULT_WORKFLOW:
        if item["key"] not in existing:
            status = WorkflowStatus(workspace_id=workspace.id, **item)
            db.session.add(status)
            created.append(status)
    db.session.flush()
    statuses = {s.key: s for s in WorkflowStatus.query.filter_by(workspace_id=workspace.id).all()}
    default_edges = [
        ("backlog", "todo"), ("todo", "in_progress"), ("in_progress", "in_review"),
        ("in_progress", "done"), ("in_review", "done"), ("in_review", "in_progress"),
        ("in_progress", "todo"), ("done", "in_progress"),
    ]
    existing_edges = {
        (t.from_status_id, t.to_status_id)
        for t in WorkflowTransition.query.filter_by(workspace_id=workspace.id).all()
    }
    for src, dst in default_edges:
        if src in statuses and dst in statuses:
            pair = (statuses[src].id, statuses[dst].id)
            if pair not in existing_edges:
                db.session.add(WorkflowTransition(workspace_id=workspace.id, from_status_id=pair[0], to_status_id=pair[1]))
    if commit:
        db.session.commit()
    return statuses


def workspace_statuses(workspace_id):
    return (
        WorkflowStatus.query.filter_by(workspace_id=workspace_id)
        .order_by(WorkflowStatus.position, WorkflowStatus.id)
        .all()
    )


def initial_status(workspace):
    statuses = workspace_statuses(workspace.id)
    for status in statuses:
        if status.is_initial:
            return status
    return statuses[0] if statuses else None


def allowed_transition_keys(workspace_id, task, statuses=None):
    statuses = statuses or workspace_statuses(workspace_id)
    by_key = {s.key: s for s in statuses}
    edges = WorkflowTransition.query.filter_by(workspace_id=workspace_id).all()
    if not edges:
        return {s.key for s in statuses}
    current = by_key.get(task.status)
    if current is None:
        return {s.key for s in statuses}
    to_ids = {e.to_status_id for e in edges if e.from_status_id == current.id}
    return {s.key for s in statuses if s.id in to_ids}


def can_transition(task, target_key, statuses=None):
    statuses = statuses or workspace_statuses(task.workspace_id)
    target = next((s for s in statuses if s.key == target_key), None)
    if target is None:
        return False
    if target.key == task.status:
        return True
    if target.is_final and task.is_blocked:
        return False
    if target.is_final and task.subtasks and any(not st.is_done and not st.archived_at for st in task.subtasks):
        return False
    return target_key in allowed_transition_keys(task.workspace_id, task, statuses)


def add_status(workspace, key, name, category, color="#5b7fa6", position=None):
    key = (key or "").strip().lower().replace(" ", "_")
    if not key or len(key) > 50:
        raise ValueError("Status key is required and must be at most 50 characters.")
    if category not in STATUS_CATEGORIES:
        raise ValueError("Invalid status category.")
    if WorkflowStatus.query.filter_by(workspace_id=workspace.id, key=key).first():
        raise ValueError("A status with this key already exists.")
    if position is None:
        last = WorkflowStatus.query.filter_by(workspace_id=workspace.id).order_by(WorkflowStatus.position.desc()).first()
        position = (last.position + 1) if last else 0
    status = WorkflowStatus(
        workspace_id=workspace.id, key=key, name=(name or key).strip()[:60],
        category=category, color=color or "#5b7fa6", position=position,
        is_final=(category == "done"),
    )
    db.session.add(status)
    db.session.flush()
    return status


def update_status(status, data):
    name = (data.get("name") or status.name).strip()[:60]
    category = data.get("category") or status.category
    if category not in STATUS_CATEGORIES:
        raise ValueError("Invalid status category.")
    status.name = name
    status.category = category
    status.is_final = category == "done"
    status.color = data.get("color") or status.color
    if "position" in data and data["position"] is not None:
        try:
            status.position = int(data["position"])
        except (TypeError, ValueError):
            raise ValueError("Position must be a number.")
    # Keep denormalized task category in sync.
    Task.query.filter_by(workspace_id=status.workspace_id, status=status.key).update({"status_category": category})


def delete_status(workspace, status):
    if status.is_initial:
        raise ValueError("The initial status cannot be deleted. Set another initial status first.")
    if Task.query.filter_by(workspace_id=workspace.id, status=status.key).count() > 0:
        raise ValueError("Tasks still use this status. Move them before deleting it.")
    WorkflowTransition.query.filter(
        (WorkflowTransition.from_status_id == status.id) | (WorkflowTransition.to_status_id == status.id)
    ).delete(synchronize_session=False)
    db.session.delete(status)


def set_transitions(workspace, pairs):
    """Replace the transition map. `pairs` is a list of (from_key, to_key)."""
    statuses = {s.key: s for s in workspace_statuses(workspace.id)}
    WorkflowTransition.query.filter_by(workspace_id=workspace.id).delete(synchronize_session=False)
    seen = set()
    for src, dst in pairs:
        if src not in statuses or dst not in statuses or src == dst:
            continue
        pair = (src, dst)
        if pair in seen:
            continue
        seen.add(pair)
        db.session.add(WorkflowTransition(
            workspace_id=workspace.id,
            from_status_id=statuses[src].id,
            to_status_id=statuses[dst].id,
        ))
