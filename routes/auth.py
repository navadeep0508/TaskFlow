from flask import Blueprint, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user
from sqlalchemy import func

from database import db
from models.base import utcnow
from models.user import User, UserRole
from models.workspace import Invitation, WorkspaceMembership
from services.invitation_service import (
    InvitationError,
    accept_invitation,
    create_reset_token,
    find_invitation,
    find_user_by_reset_token,
)
from services.notification_service import send_email
from services.rate_limit import client_key, limiter

auth_bp = Blueprint("auth", __name__)


def safe_next(target, default_endpoint="dashboard"):
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return url_for(default_endpoint)


def _first_workspace_id(user):
    membership = WorkspaceMembership.query.filter_by(user_id=user.id).order_by(WorkspaceMembership.id).first()
    return membership.workspace_id if membership else None


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))
    next_url = request.args.get("next") or request.form.get("next") or ""
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        if current_app.config.get("RATELIMIT_ENABLED"):
            key = f"{client_key('login', request)}:{email}"
            if not limiter.allow(key, 10, 900):
                flash("Too many sign-in attempts. Wait 15 minutes and try again.", "error")
                return render_template("auth/login.html", next=next_url), 429
        user = User.query.filter(func.lower(User.email) == email).first()
        if user and user.is_active and user.check_password(password):
            login_user(user, remember=str(request.form.get("remember", "")).lower() in ("1", "on", "true"))
            session.pop("workspace_id", None)
            workspace_id = _first_workspace_id(user)
            if workspace_id:
                session["workspace_id"] = workspace_id
            user.last_login_at = utcnow()
            db.session.commit()
            return redirect(safe_next(next_url))
        flash("Invalid email or password.", "error")
    return render_template("auth/login.html", next=next_url)


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))
    invite_token = request.args.get("invite") or request.form.get("invite") or ""
    invitation = find_invitation(invite_token) if invite_token else None
    if not current_app.config.get("ALLOW_REGISTRATION", True) and invitation is None:
        flash("Registration is closed for this server. Ask a workspace owner for an invitation.", "error")
        return render_template("auth/register.html", invite_token="", invitation=None), 403

    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        confirm = request.form.get("confirm_password") or ""
        skills = (request.form.get("skills") or "").strip()

        errors = []
        if len(name) < 2 or len(name) > 80:
            errors.append("Name must be between 2 and 80 characters.")
        if not email or "@" not in email or "." not in email.split("@")[-1]:
            errors.append("Enter a valid email address.")
        if len(password) < 8:
            errors.append("Password must be at least 8 characters.")
        if password != confirm:
            errors.append("Passwords do not match.")
        if email and User.query.filter(func.lower(User.email) == email).first():
            errors.append("This email is already registered. Sign in instead.")
        if errors:
            for message in errors:
                flash(message, "error")
            return render_template("auth/register.html", invite_token=invite_token, invitation=invitation)

        is_first_user = User.query.count() == 0
        user = User(
            name=name,
            email=email,
            role=UserRole.ADMIN if is_first_user else UserRole.MEMBER,
            skills=skills or None,
        )
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        login_user(user)

        if invitation is not None:
            try:
                workspace_id = accept_invitation(invitation, user)
                session["workspace_id"] = workspace_id
                flash(f"Welcome to {invitation.workspace.name}.", "success")
                return redirect(url_for("dashboard"))
            except InvitationError as exc:
                flash(str(exc), "error")
        return redirect(url_for("onboarding.index"))
    return render_template("auth/register.html", invite_token=invite_token, invitation=invitation)


@auth_bp.route("/setup", methods=["GET", "POST"])
def setup():
    if User.query.count() > 0:
        flash("Setup is already complete. Sign in with your account.", "info")
        return redirect(url_for("auth.login"))
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        confirm = request.form.get("confirm_password") or ""
        errors = []
        if len(name) < 2:
            errors.append("Enter your name.")
        if not email or "@" not in email:
            errors.append("Enter a valid email address.")
        if len(password) < 12:
            errors.append("The administrator password must be at least 12 characters.")
        if password != confirm:
            errors.append("Passwords do not match.")
        if errors:
            for message in errors:
                flash(message, "error")
            return render_template("auth/setup.html")
        user = User(name=name, email=email, role=UserRole.ADMIN)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        login_user(user)
        flash("Administrator account created. Create your first workspace.", "success")
        return redirect(url_for("onboarding.index"))
    return render_template("auth/setup.html")


@auth_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    session.pop("workspace_id", None)
    flash("You have been signed out.", "success")
    return redirect(url_for("auth.login"))


@auth_bp.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    reset_link = None
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        user = User.query.filter(func.lower(User.email) == email).first()
        if user and user.is_active:
            token = create_reset_token(user)
            link_path = url_for("auth.reset_password", token=token)
            base = current_app.config.get("APP_BASE_URL") or ""
            full_link = f"{base}{link_path}"
            delivered = send_email(
                user.email,
                "Reset your TaskFlow password",
                f"Use this link to set a new password. It expires soon:\n\n{full_link}",
            )
            if current_app.config.get("DEBUG") and not delivered:
                reset_link = link_path
        flash("If that email is registered, a password reset link has been sent.", "info")
    return render_template("auth/forgot.html", reset_link=reset_link)


@auth_bp.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    user = find_user_by_reset_token(token)
    if user is None:
        flash("This reset link is invalid or has expired.", "error")
        return redirect(url_for("auth.forgot_password"))
    if request.method == "POST":
        password = request.form.get("password") or ""
        confirm = request.form.get("confirm_password") or ""
        if len(password) < 8:
            flash("Password must be at least 8 characters.", "error")
        elif password != confirm:
            flash("Passwords do not match.", "error")
        else:
            user.set_password(password)
            user.reset_token_hash = None
            user.reset_expires_at = None
            db.session.commit()
            flash("Password updated. Sign in with your new password.", "success")
            return redirect(url_for("auth.login"))
    return render_template("auth/reset.html", token=token)
