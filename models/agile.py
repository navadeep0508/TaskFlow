from database import db
from models.base import utcnow

SPRINT_STATUSES = ("planned", "active", "completed")


class Sprint(db.Model):
    __tablename__ = "sprints"

    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.Integer, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False)
    goal = db.Column(db.Text, nullable=True)
    start_date = db.Column(db.Date, nullable=True)
    end_date = db.Column(db.Date, nullable=True)
    status = db.Column(db.String(20), nullable=False, default="planned", index=True)
    completed_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    project = db.relationship("Project", back_populates="sprints")
    tasks = db.relationship("Task", back_populates="sprint", lazy="selectin")

    __table_args__ = (
        db.CheckConstraint("status IN ('planned','active','completed')", name="ck_sprint_status"),
    )

    @property
    def active_tasks(self):
        return [t for t in self.tasks if t.archived_at is None]

    @property
    def total_points(self):
        return sum((t.story_points or 0) for t in self.active_tasks)

    @property
    def completed_points(self):
        return sum((t.story_points or 0) for t in self.active_tasks if t.is_done)

    @property
    def completed_tasks(self):
        return [t for t in self.active_tasks if t.is_done]

    @property
    def open_tasks(self):
        return [t for t in self.active_tasks if not t.is_done]

    @property
    def progress_percent(self):
        total = len(self.active_tasks)
        if not total:
            return 0
        return round(len(self.completed_tasks) * 100 / total)


class TimeEntry(db.Model):
    __tablename__ = "time_entries"

    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.Integer, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id", ondelete="CASCADE"), nullable=True, index=True)
    task_id = db.Column(db.Integer, db.ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    started_at = db.Column(db.DateTime, nullable=False)
    ended_at = db.Column(db.DateTime, nullable=True)
    duration_minutes = db.Column(db.Float, nullable=True)
    note = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    workspace = db.relationship("Workspace")
    project = db.relationship("Project")
    task = db.relationship("Task", back_populates="time_entries")
    user = db.relationship("User", lazy="selectin")

    @property
    def is_running(self):
        return self.ended_at is None

    @property
    def minutes(self):
        if self.duration_minutes is not None:
            return self.duration_minutes
        if self.ended_at is not None:
            return max(0.0, (self.ended_at - self.started_at).total_seconds() / 60.0)
        return max(0.0, (utcnow() - self.started_at).total_seconds() / 60.0)

    @property
    def hours(self):
        return round(self.minutes / 60.0, 2)


class SavedView(db.Model):
    __tablename__ = "saved_views"

    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.Integer, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id", ondelete="CASCADE"), nullable=True, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(100), nullable=False)
    view_type = db.Column(db.String(30), nullable=False, default="list")
    filters = db.Column(db.Text, nullable=True)
    sort = db.Column(db.String(60), nullable=True)
    is_favorite = db.Column(db.Boolean, default=False, nullable=False)
    is_shared = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    user = db.relationship("User", lazy="selectin")
    project = db.relationship("Project", lazy="selectin")


class Favorite(db.Model):
    __tablename__ = "favorites"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    workspace_id = db.Column(db.Integer, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    entity_type = db.Column(db.String(20), nullable=False)
    entity_id = db.Column(db.Integer, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    __table_args__ = (db.UniqueConstraint("user_id", "entity_type", "entity_id", name="uq_favorite"),)
