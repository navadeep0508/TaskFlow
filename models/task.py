from database import db
from models.base import utcnow

TASK_PRIORITIES = ("low", "medium", "high", "urgent")
PRIORITY_LABELS = {"low": "Low", "medium": "Medium", "high": "High", "urgent": "Urgent"}
PRIORITY_ORDER = {"urgent": 0, "high": 1, "medium": 2, "low": 3}
STATUS_CATEGORIES = ("backlog", "todo", "in_progress", "done")
RECURRENCE_OPTIONS = ("none", "daily", "weekly", "monthly")

DEFAULT_WORKFLOW = [
    {"key": "backlog", "name": "Backlog", "category": "backlog", "color": "#8a8f98", "position": 0, "is_initial": True, "is_final": False},
    {"key": "todo", "name": "Todo", "category": "todo", "color": "#5b7fa6", "position": 1, "is_initial": False, "is_final": False},
    {"key": "in_progress", "name": "In progress", "category": "in_progress", "color": "#c08a2e", "position": 2, "is_initial": False, "is_final": False},
    {"key": "in_review", "name": "In review", "category": "in_progress", "color": "#7d6aa8", "position": 3, "is_initial": False, "is_final": False},
    {"key": "done", "name": "Done", "category": "done", "color": "#2f6f5e", "position": 4, "is_initial": False, "is_final": True},
]


class WorkflowStatus(db.Model):
    __tablename__ = "workflow_statuses"

    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.Integer, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    key = db.Column(db.String(50), nullable=False, index=True)
    name = db.Column(db.String(60), nullable=False)
    category = db.Column(db.String(20), nullable=False, default="todo")
    color = db.Column(db.String(16), nullable=False, default="#5b7fa6")
    position = db.Column(db.Integer, nullable=False, default=0)
    is_initial = db.Column(db.Boolean, default=False, nullable=False)
    is_final = db.Column(db.Boolean, default=False, nullable=False)

    __table_args__ = (
        db.UniqueConstraint("workspace_id", "key", name="uq_workflow_status_key"),
        db.CheckConstraint("category IN ('backlog','todo','in_progress','done')", name="ck_workflow_category"),
    )

    def __repr__(self):
        return f"<WorkflowStatus {self.key}>"


class WorkflowTransition(db.Model):
    __tablename__ = "workflow_transitions"

    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.Integer, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    from_status_id = db.Column(db.Integer, db.ForeignKey("workflow_statuses.id", ondelete="CASCADE"), nullable=False)
    to_status_id = db.Column(db.Integer, db.ForeignKey("workflow_statuses.id", ondelete="CASCADE"), nullable=False)

    __table_args__ = (db.UniqueConstraint("workspace_id", "from_status_id", "to_status_id", name="uq_workflow_transition"),)


class Label(db.Model):
    __tablename__ = "task_labels"

    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.Integer, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=True, index=True)
    name = db.Column(db.String(50), nullable=False, index=True)
    color = db.Column(db.String(16), default="#5b7fa6", nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    __table_args__ = (db.UniqueConstraint("workspace_id", "name", name="uq_label_workspace_name"),)


TaskLabel = Label

task_label_links = db.Table(
    "task_label_links",
    db.Column("task_id", db.Integer, db.ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True),
    db.Column("label_id", db.Integer, db.ForeignKey("task_labels.id", ondelete="CASCADE"), primary_key=True),
    db.Column("created_at", db.DateTime, default=utcnow, nullable=False),
)


class TaskAssignee(db.Model):
    __tablename__ = "task_assignees"

    task_id = db.Column(db.Integer, db.ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)


task_watchers = db.Table(
    "task_watchers",
    db.Column("task_id", db.Integer, db.ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True),
    db.Column("user_id", db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    db.Column("created_at", db.DateTime, default=utcnow, nullable=False),
)

task_dependencies = db.Table(
    "task_dependencies",
    db.Column("task_id", db.Integer, db.ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True),
    db.Column("depends_on_task_id", db.Integer, db.ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True),
    db.Column("created_at", db.DateTime, default=utcnow, nullable=False),
)


class TaskComment(db.Model):
    __tablename__ = "task_comments"

    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(db.Integer, db.ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    author_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    body = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=True)
    edited_at = db.Column(db.DateTime, nullable=True)

    task = db.relationship("Task", back_populates="comments")
    author = db.relationship("User", lazy="selectin")


Comment = TaskComment


class TaskActivity(db.Model):
    __tablename__ = "task_activities"

    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(db.Integer, db.ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    actor_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    action = db.Column(db.String(100), nullable=False)
    details = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    task = db.relationship("Task", back_populates="activities")
    actor = db.relationship("User", lazy="selectin")


class TaskAttachment(db.Model):
    __tablename__ = "task_attachments"

    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(db.Integer, db.ForeignKey("tasks.id", ondelete="CASCADE"), nullable=True, index=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id", ondelete="CASCADE"), nullable=True, index=True)
    workspace_id = db.Column(db.Integer, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=True, index=True)
    uploaded_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    filename = db.Column(db.String(255), nullable=False)
    file_path = db.Column(db.String(500), nullable=False)
    size_bytes = db.Column(db.Integer, nullable=True)
    content_type = db.Column(db.String(120), nullable=True)
    uploaded_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    task = db.relationship("Task", back_populates="attachments")
    uploader = db.relationship("User", lazy="selectin")


Attachment = TaskAttachment


class CustomField(db.Model):
    __tablename__ = "custom_fields"

    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.Integer, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id", ondelete="CASCADE"), nullable=True, index=True)
    name = db.Column(db.String(80), nullable=False)
    field_type = db.Column(db.String(20), nullable=False, default="text")
    options = db.Column(db.Text, nullable=True)
    position = db.Column(db.Integer, default=0, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    values = db.relationship("CustomFieldValue", back_populates="field", cascade="all, delete-orphan")

    @property
    def option_list(self):
        if not self.options:
            return []
        return [o.strip() for o in self.options.split(",") if o.strip()]


class CustomFieldValue(db.Model):
    __tablename__ = "custom_field_values"

    id = db.Column(db.Integer, primary_key=True)
    custom_field_id = db.Column(db.Integer, db.ForeignKey("custom_fields.id", ondelete="CASCADE"), nullable=False, index=True)
    task_id = db.Column(db.Integer, db.ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    value = db.Column(db.Text, nullable=True)

    field = db.relationship("CustomField", back_populates="values")
    task = db.relationship("Task", back_populates="custom_field_values")

    __table_args__ = (db.UniqueConstraint("custom_field_id", "task_id", name="uq_custom_field_task"),)


class TaskTemplate(db.Model):
    __tablename__ = "task_templates"

    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.Integer, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, nullable=True)
    priority = db.Column(db.String(20), default="medium", nullable=False)
    estimate_hours = db.Column(db.Float, nullable=True)
    default_status = db.Column(db.String(50), nullable=True)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)


class Task(db.Model):
    __tablename__ = "tasks"

    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.Integer, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    identifier = db.Column(db.String(24), nullable=True, index=True)
    title = db.Column(db.String(200), nullable=False, index=True)
    description = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(50), nullable=False, default="todo", index=True)
    status_category = db.Column(db.String(20), nullable=False, default="todo", index=True)
    priority = db.Column(db.String(20), nullable=False, default="medium", index=True)
    estimate_hours = db.Column(db.Float, nullable=True)
    story_points = db.Column(db.Integer, nullable=True)
    start_date = db.Column(db.DateTime, nullable=True)
    due_date = db.Column(db.DateTime, nullable=True, index=True)
    completed_at = db.Column(db.DateTime, nullable=True)
    assigned_to = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reporter_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    parent_id = db.Column(db.Integer, db.ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True, index=True)
    milestone_id = db.Column(db.Integer, db.ForeignKey("milestones.id", ondelete="SET NULL"), nullable=True, index=True)
    goal_id = db.Column(db.Integer, db.ForeignKey("goals.id", ondelete="SET NULL"), nullable=True, index=True)
    sprint_id = db.Column(db.Integer, db.ForeignKey("sprints.id", ondelete="SET NULL"), nullable=True, index=True)
    position = db.Column(db.Float, nullable=False, default=0)
    recurrence = db.Column(db.String(20), nullable=False, default="none")
    recurrence_until = db.Column(db.Date, nullable=True)
    is_template = db.Column(db.Boolean, default=False, nullable=False, index=True)
    archived_at = db.Column(db.DateTime, nullable=True, index=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    workspace = db.relationship("Workspace")
    project = db.relationship("Project", back_populates="tasks")
    assignee = db.relationship("User", foreign_keys=[assigned_to], lazy="selectin")
    creator = db.relationship("User", foreign_keys=[created_by], lazy="selectin")
    reporter = db.relationship("User", foreign_keys=[reporter_id], lazy="selectin")
    assignees = db.relationship("User", secondary="task_assignees", lazy="selectin")
    parent = db.relationship("Task", remote_side=[id], back_populates="subtasks", lazy="selectin")
    subtasks = db.relationship("Task", back_populates="parent", lazy="selectin")
    milestone = db.relationship("Milestone", back_populates="tasks", lazy="selectin")
    goal = db.relationship("Goal", back_populates="tasks", lazy="selectin")
    sprint = db.relationship("Sprint", back_populates="tasks", lazy="selectin")
    labels = db.relationship("Label", secondary=task_label_links, lazy="selectin")
    watchers = db.relationship("User", secondary=task_watchers, lazy="selectin")
    dependencies = db.relationship(
        "Task",
        secondary=task_dependencies,
        primaryjoin=id == task_dependencies.c.task_id,
        secondaryjoin=id == task_dependencies.c.depends_on_task_id,
        lazy="selectin",
    )
    blocked_by = db.relationship(
        "Task",
        secondary=task_dependencies,
        primaryjoin=id == task_dependencies.c.depends_on_task_id,
        secondaryjoin=id == task_dependencies.c.task_id,
        lazy="selectin",
        overlaps="dependencies",
    )
    comments = db.relationship("TaskComment", back_populates="task", lazy="selectin", cascade="all, delete-orphan", order_by="TaskComment.created_at")
    activities = db.relationship("TaskActivity", back_populates="task", lazy="selectin", cascade="all, delete-orphan", order_by="TaskActivity.created_at.desc()")
    attachments = db.relationship("TaskAttachment", back_populates="task", lazy="selectin", cascade="all, delete-orphan")
    time_entries = db.relationship("TimeEntry", back_populates="task", lazy="selectin", cascade="all, delete-orphan")
    custom_field_values = db.relationship("CustomFieldValue", back_populates="task", lazy="selectin", cascade="all, delete-orphan")

    __table_args__ = (
        db.CheckConstraint("priority IN ('low','medium','high','urgent')", name="ck_task_priority"),
        db.CheckConstraint("status_category IN ('backlog','todo','in_progress','done')", name="ck_task_status_category"),
        db.CheckConstraint("recurrence IN ('none','daily','weekly','monthly')", name="ck_task_recurrence"),
        db.UniqueConstraint("project_id", "identifier", name="uq_task_identifier_project"),
    )

    @property
    def is_done(self):
        return self.status_category == "done"

    @property
    def is_overdue(self):
        if self.is_done or not self.due_date:
            return False
        return self.due_date < utcnow()

    @property
    def is_blocked(self):
        return any(not dep.is_done for dep in self.dependencies)

    @property
    def actual_hours(self):
        total = 0.0
        for entry in self.time_entries:
            if entry.duration_minutes:
                total += entry.duration_minutes
            elif entry.ended_at is None and entry.started_at is not None:
                total += max(0.0, (utcnow() - entry.started_at).total_seconds() / 60.0)
        return round(total / 60.0, 2)

    @property
    def remaining_hours(self):
        estimate = self.estimate_hours or 0
        return max(0.0, estimate - self.actual_hours)

    @property
    def cycle_time_hours(self):
        if not self.start_date or not self.completed_at:
            return None
        return round((self.completed_at - self.start_date).total_seconds() / 3600, 2)

    @property
    def priority_rank(self):
        return PRIORITY_ORDER.get(self.priority, 9)

    def get_field_value(self, field_id):
        for value in self.custom_field_values:
            if value.custom_field_id == field_id:
                return value.value
        return None

    def __repr__(self):
        return f"<Task {self.identifier or self.id} {self.title!r}>"
