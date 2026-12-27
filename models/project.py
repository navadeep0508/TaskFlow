from database import db
from models.base import utcnow

PROJECT_STATUSES = ("planning", "active", "on_hold", "completed", "archived")
PROJECT_PRIORITIES = ("low", "medium", "high", "urgent")
STATUS_LABELS = {
    "planning": "Planning",
    "active": "Active",
    "on_hold": "On hold",
    "completed": "Completed",
    "archived": "Archived",
}
PRIORITY_LABELS = {"low": "Low", "medium": "Medium", "high": "High", "urgent": "Urgent"}


class ProjectTemplate(db.Model):
    __tablename__ = "project_templates"

    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.Integer, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=True, index=True)
    name = db.Column(db.String(120), nullable=False)
    description = db.Column(db.Text, nullable=True)
    # JSON list of {milestone: {...}, tasks: [{title, description, priority, estimate_hours, offset_days, subtasks: []}]}
    structure = db.Column(db.Text, nullable=True)
    is_builtin = db.Column(db.Boolean, default=False, nullable=False)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)


class Project(db.Model):
    __tablename__ = "projects"

    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.Integer, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    title = db.Column(db.String(200), nullable=False, index=True)
    key = db.Column(db.String(12), nullable=False, index=True)
    description = db.Column(db.Text, nullable=True)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    team_id = db.Column(db.Integer, db.ForeignKey("teams.id", ondelete="SET NULL"), nullable=True, index=True)
    status = db.Column(db.String(20), nullable=False, default="planning", index=True)
    priority = db.Column(db.String(20), nullable=False, default="medium")
    color = db.Column(db.String(16), default="#2f6f5e", nullable=False)
    start_date = db.Column(db.Date, nullable=True)
    deadline = db.Column(db.Date, nullable=True)
    is_private = db.Column(db.Boolean, default=False, nullable=False)
    task_counter = db.Column(db.Integer, default=0, nullable=False)
    template_id = db.Column(db.Integer, db.ForeignKey("project_templates.id", ondelete="SET NULL"), nullable=True)
    archived_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    workspace = db.relationship("Workspace", back_populates="projects")
    creator = db.relationship("User", foreign_keys=[created_by])
    owner = db.relationship("User", foreign_keys=[owner_id], lazy="selectin")
    team = db.relationship("Team", lazy="selectin")
    tasks = db.relationship("Task", back_populates="project", lazy="dynamic", cascade="all, delete-orphan")
    members = db.relationship("ProjectMember", back_populates="project", cascade="all, delete-orphan", lazy="selectin")
    milestones = db.relationship("Milestone", back_populates="project", cascade="all, delete-orphan", lazy="selectin", order_by="Milestone.due_date")
    sprints = db.relationship("Sprint", back_populates="project", cascade="all, delete-orphan", lazy="selectin", order_by="Sprint.start_date")
    goals = db.relationship("Goal", back_populates="project", lazy="selectin")
    template = db.relationship("ProjectTemplate", lazy="selectin")

    __table_args__ = (
        db.UniqueConstraint("workspace_id", "key", name="uq_project_key_workspace"),
        db.CheckConstraint("status IN ('planning','active','on_hold','completed','archived')", name="ck_project_status"),
        db.CheckConstraint("priority IN ('low','medium','high','urgent')", name="ck_project_priority"),
    )

    def member_for(self, user_id):
        for member in self.members:
            if member.user_id == user_id:
                return member
        return None

    @property
    def is_archived(self):
        return self.status == "archived"

    @property
    def progress_percent(self):
        from models.task import Task
        rows = (
            db.session.query(Task.status_category, db.func.count(Task.id))
            .filter(Task.project_id == self.id, Task.archived_at.is_(None), Task.is_template.is_(False))
            .group_by(Task.status_category)
            .all()
        )
        total = sum(count for _, count in rows)
        if not total:
            return 0
        done = sum(count for category, count in rows if category == "done")
        return round(done * 100 / total)

    @property
    def health(self):
        """Health is derived from real task dates and the project deadline."""
        from models.task import Task
        from models.base import utcnow
        today = utcnow().date()
        overdue = (
            Task.query.filter(
                Task.project_id == self.id,
                Task.archived_at.is_(None),
                Task.is_template.is_(False),
                Task.status_category != "done",
                Task.due_date.isnot(None),
                Task.due_date < utcnow(),
            ).count()
        )
        if self.status in ("completed", "archived"):
            return {"key": "complete", "label": "Complete"}
        if overdue > 0:
            return {"key": "off_track", "label": f"{overdue} overdue"}
        if self.deadline and self.deadline < today:
            return {"key": "off_track", "label": "Past deadline"}
        if self.deadline and (self.deadline - today).days <= 7 and self.progress_percent < 70:
            return {"key": "at_risk", "label": "At risk"}
        return {"key": "on_track", "label": "On track"}

    def __repr__(self):
        return f"<Project {self.title}>"


class ProjectMember(db.Model):
    __tablename__ = "project_members"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    role = db.Column(db.String(20), nullable=False, default="member")
    added_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    project = db.relationship("Project", back_populates="members")
    user = db.relationship("User", lazy="selectin")

    __table_args__ = (db.UniqueConstraint("project_id", "user_id", name="uq_project_member"),)


class Milestone(db.Model):
    __tablename__ = "milestones"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    title = db.Column(db.String(160), nullable=False)
    description = db.Column(db.Text, nullable=True)
    due_date = db.Column(db.Date, nullable=True, index=True)
    completed_at = db.Column(db.DateTime, nullable=True)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    project = db.relationship("Project", back_populates="milestones")
    tasks = db.relationship("Task", back_populates="milestone", lazy="selectin")

    @property
    def is_overdue(self):
        return self.completed_at is None and self.due_date is not None and self.due_date < utcnow().date()

    @property
    def progress_percent(self):
        tasks = [t for t in self.tasks if t.archived_at is None]
        if not tasks:
            return 100 if self.completed_at else 0
        done = sum(1 for t in tasks if t.is_done)
        return round(done * 100 / len(tasks))


class Goal(db.Model):
    __tablename__ = "goals"

    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.Integer, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id", ondelete="CASCADE"), nullable=True, index=True)
    title = db.Column(db.String(160), nullable=False)
    description = db.Column(db.Text, nullable=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    target_value = db.Column(db.Float, nullable=True)
    current_value = db.Column(db.Float, nullable=True)
    unit = db.Column(db.String(30), nullable=True)
    due_date = db.Column(db.Date, nullable=True)
    status = db.Column(db.String(20), nullable=False, default="active")
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    project = db.relationship("Project", back_populates="goals")
    owner = db.relationship("User", foreign_keys=[owner_id], lazy="selectin")
    tasks = db.relationship("Task", back_populates="goal", lazy="selectin")

    @property
    def progress_percent(self):
        if self.target_value and self.current_value is not None and self.target_value > 0:
            return max(0, min(100, round(self.current_value * 100 / self.target_value)))
        tasks = [t for t in self.tasks if t.archived_at is None]
        if tasks:
            return round(sum(1 for t in tasks if t.is_done) * 100 / len(tasks))
        return 0
