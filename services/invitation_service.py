"""Secure invitation and password-reset tokens (hashed at rest, expiring, single-use)."""

import hashlib
import secrets
from datetime import timedelta

from flask import current_app, url_for

from database import db
from models.base import utcnow
from models.workspace import Invitation, Team, TeamMembership, WorkspaceMembership
from services.audit import log_audit
from services.notification_service import send_email


class InvitationError(ValueError):
    pass


def _hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def role_can_invite(inviter_role, target_role):
    if target_role == "owner":
        return False
    if inviter_role == "owner":
        return True
    if inviter_role == "admin":
        return target_role in ("project_manager", "team_lead", "member", "guest")
    return False


def create_invitation(workspace, email, role, invited_by, team_id=None):
    email = (email or "").strip().lower()
    if not email or "@" not in email or "." not in email.split("@")[-1]:
        raise InvitationError("Enter a valid email address.")
    if role not in ("admin", "project_manager", "team_lead", "member", "guest"):
        raise InvitationError("Invalid invitation role.")
    membership = workspace.membership_for(invited_by.id)
    if membership is None or not role_can_invite(membership.role, role):
        raise InvitationError("You cannot invite a user with this role.")
    team = None
    if team_id:
        team = db.session.get(Team, team_id)
        if team is None or team.workspace_id != workspace.id:
            raise InvitationError("Team does not belong to this workspace.")
    from sqlalchemy import func
    from models.user import User

    existing_member = (
        User.query.join(WorkspaceMembership)
        .filter(WorkspaceMembership.workspace_id == workspace.id, func.lower(User.email) == email)
        .first()
    )
    if existing_member:
        raise InvitationError("This person is already a workspace member.")

    raw_token = secrets.token_urlsafe(32)
    ttl = current_app.config.get("INVITATION_TTL_HOURS", 168)
    invitation = Invitation(
        workspace_id=workspace.id,
        email=email,
        role=role,
        team_id=team.id if team else None,
        token_hash=_hash(raw_token),
        invited_by=invited_by.id,
        expires_at=utcnow() + timedelta(hours=ttl),
    )
    db.session.add(invitation)
    db.session.flush()
    log_audit(workspace.id, invited_by.id, "invitation", invitation.id, "invitation.create", f"{email} as {role}")
    db.session.commit()

    base = current_app.config.get("APP_BASE_URL") or ""
    accept_path = url_for("onboarding.accept_invitation", token=raw_token)
    link = f"{base}{accept_path}"
    send_email(
        email,
        f"Invitation to {workspace.name} on TaskFlow",
        f"{invited_by.name} invited you to join {workspace.name} as {role}.\n\nAccept: {link}\n\nThis link expires in {ttl} hours.",
    )
    return invitation, link


def find_invitation(token):
    if not token:
        return None
    invitation = Invitation.query.filter_by(token_hash=_hash(token)).first()
    if invitation is None or not invitation.is_valid:
        return None
    return invitation


def accept_invitation(invitation, user):
    if invitation.accepted_at is not None or invitation.revoked_at is not None or invitation.expires_at <= utcnow():
        raise InvitationError("This invitation is no longer valid.")
    if user.email.lower() != invitation.email.lower():
        raise InvitationError("This invitation was sent to a different email address.")
    existing = WorkspaceMembership.query.filter_by(workspace_id=invitation.workspace_id, user_id=user.id).first()
    if existing is None:
        db.session.add(WorkspaceMembership(workspace_id=invitation.workspace_id, user_id=user.id, role=invitation.role))
    if invitation.team_id:
        existing_team = TeamMembership.query.filter_by(team_id=invitation.team_id, user_id=user.id).first()
        if existing_team is None:
            db.session.add(TeamMembership(team_id=invitation.team_id, user_id=user.id))
    invitation.accepted_at = utcnow()
    invitation.accepted_by = user.id
    log_audit(invitation.workspace_id, user.id, "invitation", invitation.id, "invitation.accept", user.email)
    db.session.commit()
    return invitation.workspace_id


def revoke_invitation(invitation, actor):
    invitation.revoked_at = utcnow()
    log_audit(invitation.workspace_id, actor.id, "invitation", invitation.id, "invitation.revoke", invitation.email)
    db.session.commit()


def create_reset_token(user):
    raw_token = secrets.token_urlsafe(32)
    ttl = current_app.config.get("RESET_TTL_HOURS", 2)
    user.reset_token_hash = _hash(raw_token)
    user.reset_expires_at = utcnow() + timedelta(hours=ttl)
    db.session.commit()
    return raw_token


def find_user_by_reset_token(token):
    if not token:
        return None
    from models.user import User

    user = User.query.filter_by(reset_token_hash=_hash(token)).first()
    if user is None or user.reset_expires_at is None or user.reset_expires_at <= utcnow():
        return None
    return user
