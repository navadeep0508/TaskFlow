import logging
import smtplib
from datetime import timedelta
from email.message import EmailMessage

from flask import current_app

from database import db
from models.base import utcnow
from models.governance import Notification
from models.task import Task
from models.user import User

logger = logging.getLogger(__name__)


def send_email(to_email, subject, body):
    """Best-effort email delivery. Returns True when the message was accepted."""
    cfg = current_app.config
    host = cfg.get("SMTP_HOST")
    if not host:
        return False
    try:
        message = EmailMessage()
        message["From"] = cfg.get("SMTP_FROM", "TaskFlow <no-reply@taskflow.local>")
        message["To"] = to_email
        message["Subject"] = subject
        message.set_content(body)
        port = int(cfg.get("SMTP_PORT", 587))
        with smtplib.SMTP(host, port, timeout=10) as smtp:
            if cfg.get("SMTP_USE_TLS", True):
                smtp.starttls()
            if cfg.get("SMTP_USERNAME"):
                smtp.login(cfg["SMTP_USERNAME"], cfg.get("SMTP_PASSWORD", ""))
            smtp.send_message(message)
        return True
    except Exception as exc:  # never let notification delivery break a request
        logger.warning("Email delivery failed: %s", type(exc).__name__)
        return False


def notify(user_id, title, message, category="system", url=None, workspace_id=None, actor_id=None,
           source_type=None, source_id=None, email_subject=None):
    user = db.session.get(User, user_id)
    if user is None or not user.is_active:
        return None
    if actor_id and user_id == actor_id:
        return None
    pref = user.preference
    if pref is not None and not pref.notification_in_app:
        return None
    notification = Notification(
        user_id=user_id,
        workspace_id=workspace_id,
        actor_id=actor_id,
        title=title[:160],
        message=message,
        category=category,
        url=(url or "")[:400] or None,
        source_type=source_type,
        source_id=source_id,
    )
    db.session.add(notification)
    if pref is not None and pref.notification_email and user.email:
        base = current_app.config.get("APP_BASE_URL") or ""
        link = f"{base}{url}" if url else base
        send_email(user.email, email_subject or title, f"{message}\n\n{link}".strip())
    return notification


def notify_many(user_ids, title, message, **kwargs):
    created = []
    for user_id in set(user_ids):
        item = notify(user_id, title, message, **kwargs)
        if item is not None:
            created.append(item)
    return created


def enqueue_due_soon_notifications(workspace_id=None, hours=24, actor_id=None):
    """Create notifications for tasks and milestones due within the next `hours`.

    Run from a scheduler or cron with: flask --app app notify-due
    """
    now = utcnow()
    upper = now + timedelta(hours=hours)
    query = Task.query.filter(
        Task.due_date.isnot(None),
        Task.status_category != "done",
        Task.archived_at.is_(None),
        Task.is_template.is_(False),
        Task.due_date >= now,
        Task.due_date <= upper,
    )
    if workspace_id:
        query = query.filter(Task.workspace_id == workspace_id)
    queued = 0
    for task in query.all():
        recipients = {w.id for w in task.watchers} | {a.id for a in task.assignees}
        if task.assigned_to:
            recipients.add(task.assigned_to)
        if not recipients:
            continue
        for user_id in recipients:
            exists = Notification.query.filter_by(
                user_id=user_id,
                source_type="task_due_soon",
                source_id=task.id,
                is_read=False,
            ).first()
            if exists:
                continue
            url = f"/projects/{task.project_id}/board?task={task.id}"
            notify(
                user_id,
                f"Task due soon: {task.title}",
                f"{task.identifier or ('#' + str(task.id))} is due {task.due_date.strftime('%d %b %H:%M')} UTC.",
                category="due_date",
                url=url,
                workspace_id=task.workspace_id,
                actor_id=actor_id,
                source_type="task_due_soon",
                source_id=task.id,
            )
            queued += 1

    from models.project import Milestone
    milestone_query = Milestone.query.filter(
        Milestone.completed_at.is_(None),
        Milestone.due_date.isnot(None),
        Milestone.due_date >= now.date(),
        Milestone.due_date <= upper.date(),
    )
    if workspace_id:
        milestone_query = milestone_query.join(Milestone.project).filter_by(workspace_id=workspace_id)
    for milestone in milestone_query.all():
        project = milestone.project
        for membership in project.workspace.memberships:
            if membership.role == "guest":
                continue
            exists = Notification.query.filter_by(
                user_id=membership.user_id,
                source_type="milestone_due_soon",
                source_id=milestone.id,
                is_read=False,
            ).first()
            if exists:
                continue
            notify(
                membership.user_id,
                f"Milestone due soon: {milestone.title}",
                f"{project.title} milestone is due {milestone.due_date.strftime('%d %b')}.",
                category="due_date",
                url=f"/projects/{project.id}/milestones",
                workspace_id=project.workspace_id,
                actor_id=actor_id,
                source_type="milestone_due_soon",
                source_id=milestone.id,
            )
            queued += 1
    if queued:
        db.session.commit()
    return queued
