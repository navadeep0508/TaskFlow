"""Personal API token helpers."""

import hashlib
import secrets

from database import db
from models.base import utcnow
from models.user import ApiToken


def _hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_api_token(user, name):
    name = (name or "API token").strip()[:80] or "API token"
    raw = "tf_" + secrets.token_urlsafe(32)
    token = ApiToken(user_id=user.id, name=name, token_hash=_hash(raw))
    db.session.add(token)
    db.session.commit()
    return token, raw


def authenticate_bearer(raw):
    if not raw:
        return None, None
    token = ApiToken.query.filter_by(token_hash=_hash(raw)).first()
    if token is None or token.revoked_at is not None:
        return None, None
    user = token.user
    if user is None or not user.is_active:
        return None, None
    token.last_used_at = utcnow()
    db.session.commit()
    return user, token


def revoke_api_token(user, token_id):
    token = ApiToken.query.filter_by(id=token_id, user_id=user.id, revoked_at=None).first()
    if token is None:
        return False
    token.revoked_at = utcnow()
    db.session.commit()
    return True
