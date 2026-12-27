from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required
from sqlalchemy import func

from database import db
from models.user import ApiToken, User
from services.api_auth import create_api_token, revoke_api_token
from utils.parsing import parse_bool, to_float

profile_bp = Blueprint("profile", __name__, url_prefix="/profile")


@profile_bp.route("")
@login_required
def details():
    tokens = ApiToken.query.filter_by(user_id=current_user.id, revoked_at=None).order_by(ApiToken.created_at.desc()).all()
    new_token = session.pop("new_api_token", None)
    return render_template("profile/index.html", tokens=tokens, new_api_token=new_token)


@profile_bp.route("/update", methods=["POST"])
@login_required
def update():
    name = (request.form.get("name") or "").strip()
    email = (request.form.get("email") or "").strip().lower()
    if len(name) < 2 or len(name) > 80:
        flash("Name must be between 2 and 80 characters.", "error")
        return redirect(url_for("profile.details"))
    if not email or "@" not in email or "." not in email.split("@")[-1]:
        flash("Enter a valid email address.", "error")
        return redirect(url_for("profile.details"))
    existing = User.query.filter(func.lower(User.email) == email, User.id != current_user.id).first()
    if existing:
        flash("This email is already in use.", "error")
        return redirect(url_for("profile.details"))
    current_user.name = name
    current_user.email = email
    current_user.timezone = (request.form.get("timezone") or "UTC").strip()[:64] or "UTC"
    current_user.skills = (request.form.get("skills") or "").strip()[:2000] or None
    db.session.commit()
    flash("Profile updated.", "success")
    return redirect(url_for("profile.details"))


@profile_bp.route("/password", methods=["POST"])
@login_required
def update_password():
    current_password = request.form.get("current_password") or ""
    new_password = request.form.get("new_password") or ""
    confirm = request.form.get("confirm_password") or ""
    if not current_user.check_password(current_password):
        flash("Your current password is not correct.", "error")
    elif len(new_password) < 8:
        flash("The new password must be at least 8 characters.", "error")
    elif new_password != confirm:
        flash("The new passwords do not match.", "error")
    else:
        current_user.set_password(new_password)
        db.session.commit()
        flash("Password changed.", "success")
    return redirect(url_for("profile.details"))


@profile_bp.route("/preferences", methods=["POST"])
@login_required
def update_preferences():
    pref = current_user.get_preference()
    pref.notification_in_app = parse_bool(request.form.get("notification_in_app"))
    pref.notification_email = parse_bool(request.form.get("notification_email"))
    default_view = request.form.get("default_view", "board")
    if default_view not in ("board", "list", "table", "calendar", "timeline"):
        default_view = "board"
    pref.default_view = default_view
    capacity = to_float(request.form.get("capacity_hours"))
    if capacity is not None and (capacity <= 0 or capacity > 168):
        flash("Weekly capacity must be between 1 and 168 hours.", "error")
        return redirect(url_for("profile.details"))
    pref.capacity_hours = capacity
    db.session.commit()
    flash("Preferences saved.", "success")
    return redirect(url_for("profile.details"))


@profile_bp.route("/api-tokens", methods=["POST"])
@login_required
def create_token():
    token, raw = create_api_token(current_user, request.form.get("name", "API token"))
    session["new_api_token"] = raw
    flash("API token created. Copy it now: it is shown only once.", "success")
    return redirect(url_for("profile.details"))


@profile_bp.route("/api-tokens/<int:token_id>/revoke", methods=["POST"])
@login_required
def revoke_token(token_id):
    if revoke_api_token(current_user, token_id):
        flash("API token revoked.", "success")
    else:
        flash("Token not found.", "error")
    return redirect(url_for("profile.details"))
