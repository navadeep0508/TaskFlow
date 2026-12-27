import enum

from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash

from database import db
from models.base import utcnow


class UserRole(enum.Enum):
    """Legacy platform-level role, kept for backward compatibility."""

    ADMIN = "admin"
    MEMBER = "member"


DEFAULT_ROLE_PERMISSIONS = {
    UserRole.ADMIN.value: {"api.access", "audit.view", "admin.permissions.manage"},
    UserRole.MEMBER.value: {"api.access"},
}


class RolePermission(db.Model):
    __tablename__ = "role_permissions"

    id = db.Column(db.Integer, primary_key=True)
    role = db.Column(db.String(50), nullable=False, index=True)
    permission = db.Column(db.String(100), nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    __table_args__ = (db.UniqueConstraint("role", "permission", name="uq_role_permission"),)


class UserPreference(db.Model):
    __tablename__ = "user_preferences"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    notification_in_app = db.Column(db.Boolean, default=True, nullable=False)
    notification_email = db.Column(db.Boolean, default=False, nullable=False)
    default_view = db.Column(db.String(30), default="board", nullable=False)
    theme = db.Column(db.String(20), default="light", nullable=False)
    week_start = db.Column(db.Integer, default=0, nullable=False)
    capacity_hours = db.Column(db.Float, nullable=True)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    user = db.relationship("User", back_populates="preference")


class User(UserMixin, db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False, index=True)
    password = db.Column(db.String(255), nullable=False)
    role = db.Column(db.Enum(UserRole), nullable=False, default=UserRole.MEMBER)
    skills = db.Column(db.Text, nullable=True)
    timezone = db.Column(db.String(64), default="UTC", nullable=False)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    last_login_at = db.Column(db.DateTime, nullable=True)
    reset_token_hash = db.Column(db.String(128), nullable=True, index=True)
    reset_expires_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    memberships = db.relationship("WorkspaceMembership", back_populates="user", cascade="all, delete-orphan", lazy="selectin")
    preference = db.relationship("UserPreference", back_populates="user", uselist=False, cascade="all, delete-orphan")

    def set_password(self, password):
        if not password or len(password) < 8:
            raise ValueError("Password must be at least 8 characters long.")
        self.password = generate_password_hash(password)

    def check_password(self, password):
        if not password:
            return False
        return check_password_hash(self.password, password)

    def is_admin(self):
        return self.role == UserRole.ADMIN

    @property
    def role_value(self):
        return self.role.value if self.role else UserRole.MEMBER.value

    def get_preference(self):
        if self.preference is None:
            self.preference = UserPreference(user_id=self.id)
            db.session.add(self.preference)
        return self.preference

    @property
    def initials(self):
        parts = [p for p in (self.name or "").split() if p]
        if not parts:
            return "?"
        if len(parts) == 1:
            return parts[0][:2].upper()
        return (parts[0][0] + parts[-1][0]).upper()

    def __repr__(self):
        return f"<User {self.name} ({self.email})>"


class ApiToken(db.Model):
    __tablename__ = "api_tokens"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(80), nullable=False)
    token_hash = db.Column(db.String(128), unique=True, nullable=False, index=True)
    last_used_at = db.Column(db.DateTime, nullable=True)
    revoked_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    user = db.relationship("User", lazy="selectin")
