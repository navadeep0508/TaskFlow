from database import db
from models.base import utcnow

WORKSPACE_ROLES = ("owner", "admin", "project_manager", "team_lead", "member", "guest")
ROLE_LABELS = {
    "owner": "Workspace owner",
    "admin": "Workspace administrator",
    "project_manager": "Project manager",
    "team_lead": "Team lead",
    "member": "Member",
    "guest": "Guest (read-only)",
}


class Workspace(db.Model):
    __tablename__ = "workspaces"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False, index=True)
    slug = db.Column(db.String(80), unique=True, nullable=False, index=True)
    description = db.Column(db.Text, nullable=True)
    color = db.Column(db.String(16), default="#2f6f5e", nullable=False)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True)
    capacity_hours = db.Column(db.Float, default=40.0, nullable=False)
    timezone = db.Column(db.String(64), default="UTC", nullable=False)
    week_start = db.Column(db.Integer, default=0, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    owner = db.relationship("User", foreign_keys=[owner_id])
    memberships = db.relationship("WorkspaceMembership", back_populates="workspace", cascade="all, delete-orphan", lazy="selectin")
    teams = db.relationship("Team", back_populates="workspace", cascade="all, delete-orphan", lazy="selectin")
    projects = db.relationship("Project", back_populates="workspace", cascade="all, delete-orphan", lazy="selectin")
    invitations = db.relationship("Invitation", back_populates="workspace", cascade="all, delete-orphan", lazy="selectin")

    def membership_for(self, user_id):
        for membership in self.memberships:
            if membership.user_id == user_id:
                return membership
        return None

    def __repr__(self):
        return f"<Workspace {self.name}>"


class WorkspaceMembership(db.Model):
    __tablename__ = "workspace_memberships"

    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.Integer, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    role = db.Column(db.String(30), nullable=False, default="member", index=True)
    joined_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    workspace = db.relationship("Workspace", back_populates="memberships")
    user = db.relationship("User", back_populates="memberships", lazy="selectin")

    __table_args__ = (
        db.UniqueConstraint("workspace_id", "user_id", name="uq_workspace_member"),
        db.CheckConstraint(
            "role IN ('owner','admin','project_manager','team_lead','member','guest')",
            name="ck_workspace_member_role",
        ),
    )


class Team(db.Model):
    __tablename__ = "teams"

    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.Integer, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(100), nullable=False)
    description = db.Column(db.Text, nullable=True)
    lead_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    workspace = db.relationship("Workspace", back_populates="teams")
    lead = db.relationship("User", foreign_keys=[lead_id], lazy="selectin")
    memberships = db.relationship("TeamMembership", back_populates="team", cascade="all, delete-orphan", lazy="selectin")

    __table_args__ = (db.UniqueConstraint("workspace_id", "name", name="uq_team_name_workspace"),)


class TeamMembership(db.Model):
    __tablename__ = "team_memberships"

    id = db.Column(db.Integer, primary_key=True)
    team_id = db.Column(db.Integer, db.ForeignKey("teams.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    role = db.Column(db.String(20), nullable=False, default="member")
    joined_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    team = db.relationship("Team", back_populates="memberships")
    user = db.relationship("User", lazy="selectin")

    __table_args__ = (db.UniqueConstraint("team_id", "user_id", name="uq_team_member"),)


class Invitation(db.Model):
    __tablename__ = "invitations"

    id = db.Column(db.Integer, primary_key=True)
    workspace_id = db.Column(db.Integer, db.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    email = db.Column(db.String(120), nullable=False, index=True)
    role = db.Column(db.String(30), nullable=False, default="member")
    team_id = db.Column(db.Integer, db.ForeignKey("teams.id", ondelete="SET NULL"), nullable=True)
    token_hash = db.Column(db.String(128), unique=True, nullable=False, index=True)
    invited_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    expires_at = db.Column(db.DateTime, nullable=False)
    accepted_at = db.Column(db.DateTime, nullable=True)
    accepted_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    revoked_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    workspace = db.relationship("Workspace", back_populates="invitations")
    team = db.relationship("Team", lazy="selectin")
    inviter = db.relationship("User", foreign_keys=[invited_by], lazy="selectin")

    @property
    def is_valid(self):
        return self.accepted_at is None and self.revoked_at is None and self.expires_at > utcnow()
