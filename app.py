import logging
import os

import click
from dotenv import load_dotenv

load_dotenv()

from flask import Flask, abort, g, jsonify, redirect, render_template, request, session, url_for
from flask_login import current_user
from flask_wtf.csrf import CSRFError
from sqlalchemy import text

from config import get_config
from database import db
from extensions import csrf, login_manager
from models import (
    AuditLog,
    Notification,
    Project,
    PROJECT_PRIORITIES,
    PROJECT_STATUSES,
    STATUS_LABELS,
    TASK_PRIORITIES,
    PRIORITY_LABELS,
    TimeEntry,
    User,
    UserRole,
    Workspace,
    WorkspaceMembership,
)
from services.ai_service import AIService
from services.firebase_db import get_firestore_client, is_firestore_configured
from services.notification_service import enqueue_due_soon_notifications
from services.permissions import (
    can_access_project,
    can_delete_task,
    can_edit_comment,
    can_edit_task,
    can_manage_project,
    can_transition_task,
    has_permission,
)
from services.project_service import ensure_builtin_templates
from services.rate_limit import client_key, limiter
from services.workflow_service import ensure_default_workflow, workspace_statuses
from utils.time import format_hours, humanize_datetime

logger = logging.getLogger(__name__)

WORKSPACE_FREE_ENDPOINTS = {
    "static",
    "home",
    "landing",
    "auth.login",
    "auth.register",
    "auth.logout",
    "auth.setup",
    "auth.forgot_password",
    "auth.reset_password",
    "onboarding.index",
    "onboarding.create",
    "onboarding.accept_invitation",
    "workspace.accept_invitation",
    "profile.details",
    "profile.update",
    "profile.update_password",
    "profile.update_preferences",
    "profile.api_tokens",
    "profile.create_api_token",
    "profile.revoke_api_token",
}


def create_app(config_object=None):
    instance_dir = "/tmp/instance" if os.getenv("VERCEL") else None
    app = Flask(__name__, instance_relative_config=True, instance_path=instance_dir)
    config = config_object or get_config()
    app.config.from_object(config)

    if not app.config.get("SECRET_KEY"):
        app.config["SECRET_KEY"] = "dev-secret-key-change-me"

    upload_folder = app.config.get("UPLOAD_FOLDER") or os.path.join(app.instance_path, "uploads")
    if not os.path.isabs(upload_folder):
        upload_folder = os.path.join(app.root_path, upload_folder)
    app.config["UPLOAD_FOLDER"] = os.path.abspath(upload_folder)
    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
    os.makedirs(app.instance_path, exist_ok=True)

    logging.basicConfig(
        level=logging.INFO if not app.config.get("DEBUG") else logging.DEBUG,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    db.init_app(app)

    # Initialize Firebase Admin SDK (server-side only, service account auth).
    # Browsers never touch Firestore directly; all access goes through Flask.
    if is_firestore_configured(app.config):
        try:
            get_firestore_client(app.config)
            app.config["FIRESTORE_READY"] = True
            logger.info("Firebase Firestore initialized (project=%s)", app.config.get("FIREBASE_PROJECT_ID"))
        except Exception as exc:
            app.config["FIRESTORE_READY"] = False
            logger.warning("Firebase Firestore initialization failed: %s", type(exc).__name__)
    else:
        app.config["FIRESTORE_READY"] = False

    login_manager.init_app(app)
    csrf.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "Please log in to access this page."
    login_manager.login_message_category = "info"

    @login_manager.user_loader
    def load_user(user_id):
        try:
            user = db.session.get(User, int(user_id))
        except (TypeError, ValueError):
            return None
        if user is None or not user.is_active:
            return None
        return user

    @login_manager.unauthorized_handler
    def unauthorized():
        if request.path.startswith("/api/"):
            return jsonify({"error": {"code": "unauthenticated", "message": "Authentication required."}}), 401
        next_url = request.full_path if request.method == "GET" else None
        return redirect(url_for("auth.login", next=next_url))

    app.extensions["ai_service"] = AIService.from_config(app.config)

    from routes.admin import admin_bp
    from routes.ai_planning import ai_planning_bp
    from routes.api import api_bp
    from routes.api_tasks import api_task_bp
    from routes.auth import auth_bp
    from routes.collaboration import collab_bp
    from routes.onboarding import onboarding_bp
    from routes.planning import planning_bp
    from routes.profile import profile_bp
    from routes.project import project_bp
    from routes.task import task_bp
    from routes.time_routes import time_bp
    from routes.workspace import workspace_bp

    for blueprint in (
        auth_bp, onboarding_bp, workspace_bp, profile_bp, project_bp, task_bp, planning_bp,
        time_bp, collab_bp, admin_bp, ai_planning_bp, api_bp, api_task_bp,
    ):
        app.register_blueprint(blueprint)

    # API blueprint handles its own CSRF validation (token header or bearer token).
    csrf.exempt(api_bp)
    csrf.exempt(api_task_bp)

    @app.before_request
    def load_request_context():
        g.workspaces = []
        g.workspace = None
        g.membership = None
        g.api_user = None
        g.api_token = None
        if request.endpoint == "static":
            return None

        if request.path.startswith("/api/"):
            token_header = request.headers.get("Authorization", "")
            if token_header.lower().startswith("bearer "):
                from services.api_auth import authenticate_bearer
                user, token = authenticate_bearer(token_header[7:].strip())
                if user is None:
                    return jsonify({"error": {"code": "invalid_token", "message": "Invalid or expired API token."}}), 401
                g.api_user = user
                g.api_token = token
                from flask_login import login_user
                login_user(user, remember=False)
            elif request.method in ("POST", "PUT", "PATCH", "DELETE"):
                from flask_wtf.csrf import validate_csrf
                from wtforms.validators import ValidationError
                try:
                    validate_csrf(request.headers.get("X-CSRF-Token") or request.headers.get("X-CSRFToken"))
                except ValidationError:
                    return jsonify({"error": {"code": "csrf_failed", "message": "Missing or invalid CSRF token."}}), 400
            if app.config.get("RATELIMIT_ENABLED"):
                if not limiter.allow(client_key("api", request), 600, 60):
                    return jsonify({"error": {"code": "rate_limited", "message": "Too many requests."}}), 429

        if not current_user.is_authenticated:
            return None
        memberships = (
            WorkspaceMembership.query.filter_by(user_id=current_user.id)
            .join(Workspace)
            .order_by(Workspace.name)
            .all()
        )
        g.workspaces = [m for m in memberships if m.workspace is not None]
        if not g.workspaces:
            return None

        requested = None
        if request.path.startswith("/api/"):
            requested = request.headers.get("X-Workspace-Id") or request.args.get("workspace_id")
        if requested is not None and requested != "":
            try:
                requested_id = int(requested)
            except (TypeError, ValueError):
                abort(400)
            membership = next((m for m in g.workspaces if m.workspace_id == requested_id), None)
            if membership is None:
                abort(403)
            g.membership = membership
            g.workspace = membership.workspace
        else:
            session_workspace = session.get("workspace_id")
            membership = next((m for m in g.workspaces if m.workspace_id == session_workspace), None)
            if membership is None:
                membership = g.workspaces[0]
                session["workspace_id"] = membership.workspace_id
            g.membership = membership
            g.workspace = membership.workspace
        return None

    @app.before_request
    def require_workspace_for_pages():
        if request.path.startswith("/api/") or request.endpoint == "static":
            return None
        if not current_user.is_authenticated:
            return None
        if request.endpoint in WORKSPACE_FREE_ENDPOINTS:
            return None
        if g.workspace is None:
            return redirect(url_for("onboarding.index"))
        return None

    @app.after_request
    def security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; "
            "frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
        )
        if request.is_secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if request.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.context_processor
    def inject_globals():
        workspace = getattr(g, "workspace", None)
        membership = getattr(g, "membership", None)
        unread = 0
        running = None
        statuses = []
        if current_user.is_authenticated:
            unread = Notification.query.filter_by(user_id=current_user.id, is_read=False).count()
            if workspace is not None:
                statuses = workspace_statuses(workspace.id)
                running = TimeEntry.query.filter_by(
                    user_id=current_user.id, workspace_id=workspace.id, ended_at=None
                ).first()
        user_workspaces = [m.workspace for m in getattr(g, "workspaces", [])]

        def can(permission):
            return has_permission(permission, workspace=workspace, membership=membership)

        from flask_wtf.csrf import generate_csrf

        return {
            "current_workspace": workspace,
            "workspaces": user_workspaces,
            "membership": membership,
            "unread_notifications_count": unread,
            "workspace_statuses": statuses,
            "running_timer": running,
            "PROJECT_STATUSES": PROJECT_STATUSES,
            "PROJECT_PRIORITIES": PROJECT_PRIORITIES,
            "STATUS_LABELS": STATUS_LABELS,
            "TASK_PRIORITIES": TASK_PRIORITIES,
            "PRIORITY_LABELS": PRIORITY_LABELS,
            "can": can,
            "can_project": lambda project, write=False: can_access_project(project, write=write),
            "can_manage_project": lambda project: can_manage_project(project),
            "can_edit_task": lambda task: can_edit_task(task),
            "can_delete_task": lambda task: can_delete_task(task),
            "can_transition_task": lambda task: can_transition_task(task),
            "can_edit_comment": lambda comment: can_edit_comment(comment),
            "csrf_token": generate_csrf,
            "app_name": "TaskFlow",
            "current_year": 2026,
        }

    app.jinja_env.filters["timeago"] = humanize_datetime
    app.jinja_env.filters["hours"] = format_hours

    app.jinja_env.globals.update(format_hours=format_hours, timeago=humanize_datetime)

    def _error_response(code, title, message):
        if request.path.startswith("/api/") or request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return jsonify({"error": {"code": title.lower().replace(" ", "_"), "message": message}}), code
        return render_template("errors/error.html", code=code, title=title, message=message), code

    @app.errorhandler(400)
    def bad_request(error):
        return _error_response(400, "Bad request", "The request could not be understood.")

    @app.errorhandler(403)
    def forbidden(error):
        return _error_response(403, "Access denied", "You do not have permission to open this resource.")

    @app.errorhandler(404)
    def not_found(error):
        return _error_response(404, "Page not found", "The page you asked for does not exist.")

    @app.errorhandler(405)
    def method_not_allowed(error):
        return _error_response(405, "Method not allowed", "This action is not allowed on this resource.")

    @app.errorhandler(413)
    def too_large(error):
        if request.path.startswith("/api/"):
            return jsonify({"error": {"code": "file_too_large", "message": "The upload is too large."}}), 413
        return _error_response(413, "File too large", "The upload is larger than the allowed limit.")

    @app.errorhandler(429)
    def rate_limited(error):
        return _error_response(429, "Too many requests", "Please wait and try again.")

    @app.errorhandler(CSRFError)
    def csrf_error(error):
        if request.path.startswith("/api/") or request.is_json:
            return jsonify({"error": {"code": "csrf_failed", "message": "Missing or invalid CSRF token."}}), 400
        return _error_response(400, "Session expired", "The form expired. Go back, reload the page and try again.")

    @app.errorhandler(500)
    def server_error(error):
        db.session.rollback()
        logger.exception("Unhandled server error")
        return _error_response(500, "Something went wrong", "The server could not complete the request.")

    @app.route("/")
    def home():
        if current_user.is_authenticated:
            return redirect(url_for("dashboard"))
        return render_template("public/landing.html")

    @app.route("/landing")
    def landing():
        if current_user.is_authenticated:
            return redirect(url_for("dashboard"))
        return render_template("public/landing.html")

    @app.route("/dashboard")
    def dashboard():
        if not current_user.is_authenticated:
            return redirect(url_for("auth.login", next="/dashboard"))
        if g.workspace is None:
            return redirect(url_for("onboarding.index"))
        from services.reporting_service import workspace_dashboard

        metrics = workspace_dashboard(g.workspace, current_user, g.membership)
        return render_template("workspace/dashboard.html", **metrics)

    @app.route("/board")
    def board_redirect():
        if not current_user.is_authenticated:
            return redirect(url_for("auth.login", next="/board"))
        if g.workspace is None:
            return redirect(url_for("onboarding.index"))
        from services.project_service import accessible_project_ids

        scope = accessible_project_ids(g.workspace, current_user, g.membership)
        query = Project.query.filter(
            Project.workspace_id == g.workspace.id,
            Project.status != "archived",
        )
        if scope is not None:
            query = query.filter(Project.id.in_(scope)) if scope else query.filter(db.false())
        project = query.order_by(Project.updated_at.desc(), Project.id.asc()).first()
        if project is None:
            return redirect(url_for("project.projects"))
        return redirect(url_for("project.board", project_id=project.id))

    @app.route("/healthz")
    def healthz():
        try:
            db.session.execute(text("SELECT 1"))
            db_status = "ok"
        except Exception as exc:
            logger.error("Health check failed: %s", type(exc).__name__)
            return jsonify({"status": "degraded", "database": "unavailable"}), 503

        firebase_status = "not_configured"
        if app.config.get("FIRESTORE_READY"):
            firebase_status = "ok"
        elif app.config.get("FIREBASE_ENABLED"):
            firebase_status = "configured_not_initialized"

        return jsonify(
            {
                "status": "ok",
                "database": db_status,
                "firebase": firebase_status,
            }
        ), 200

    @app.cli.command("init-db")
    def init_db_command():
        """Create all tables for local development."""
        with app.app_context():
            db.create_all()
            ensure_builtin_templates()
        click.echo("Database tables created.")

    @app.cli.command("create-admin")
    @click.option("--email", default=None, help="Admin email (or TASKFLOW_ADMIN_EMAIL).")
    @click.option("--password", default=None, help="Admin password (or TASKFLOW_ADMIN_PASSWORD).")
    @click.option("--name", default="Administrator", help="Admin display name.")
    def create_admin_command(email, password, name):
        """Create the first administrator without any default credentials."""
        email = (email or os.getenv("TASKFLOW_ADMIN_EMAIL") or "").strip().lower()
        password = password or os.getenv("TASKFLOW_ADMIN_PASSWORD") or ""
        if not email or "@" not in email:
            raise click.ClickException("Provide --email or set TASKFLOW_ADMIN_EMAIL.")
        if len(password) < 12:
            raise click.ClickException("The administrator password must be at least 12 characters.")
        with app.app_context():
            existing = User.query.filter_by(email=email).first()
            if existing:
                raise click.ClickException("A user with this email already exists.")
            admin = User(name=name, email=email, role=UserRole.ADMIN)
            admin.set_password(password)
            db.session.add(admin)
            db.session.flush()
            workspace = Workspace(name=f"{name}'s workspace", slug=f"workspace-{admin.id}", owner_id=admin.id)
            db.session.add(workspace)
            db.session.flush()
            db.session.add(WorkspaceMembership(workspace_id=workspace.id, user_id=admin.id, role="owner"))
            ensure_default_workflow(workspace, commit=False)
            db.session.commit()
        click.echo(f"Administrator {email} created with a workspace.")

    @app.cli.command("notify-due")
    @click.option("--hours", default=24, show_default=True)
    def notify_due_command(hours):
        """Queue due-soon notifications. Run from cron every 15-60 minutes."""
        with app.app_context():
            count = enqueue_due_soon_notifications(hours=hours)
        click.echo(f"Queued {count} notifications.")

    @app.cli.command("seed-templates")
    def seed_templates_command():
        with app.app_context():
            ensure_builtin_templates()
        click.echo("Built-in project templates are ready.")

    @app.cli.command("sync-firestore")
    @click.option("--workspace-id", type=int, default=None, help="Sync a single workspace ID (defaults to all).")
    def sync_firestore_command(workspace_id):
        """Mirror workspace records into Firebase Cloud Firestore (free Spark tier)."""
        from services.firebase_db import is_firestore_configured, sync_workspace_to_firestore

        if not is_firestore_configured(app.config):
            raise click.ClickException(
                "Firestore is not configured. Set FIREBASE_ENABLED=1, FIREBASE_PROJECT_ID, "
                "and GOOGLE_APPLICATION_CREDENTIALS."
            )
        with app.app_context():
            targets = [Workspace.query.get(workspace_id)] if workspace_id else Workspace.query.all()
            targets = [w for w in targets if w is not None]
            if not targets:
                raise click.ClickException("No matching workspaces found.")
            for ws in targets:
                summary = sync_workspace_to_firestore(ws.id, app.config)
                click.echo(f"Synced workspace '{ws.name}' ({ws.id}): {summary}")

    if app.config.get("AUTO_CREATE_DB"):
        with app.app_context():
            try:
                db.create_all()
                ensure_builtin_templates()
            except Exception as exc:
                logger.warning("Could not auto-create database: %s", type(exc).__name__)

    return app


app = create_app()


if __name__ == "__main__":
    app.run(debug=app.config.get("DEBUG", False), host="127.0.0.1", port=int(os.getenv("PORT", "5000")))
