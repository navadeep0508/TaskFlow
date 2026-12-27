import mimetypes
import os
import uuid

from flask import current_app
from werkzeug.utils import secure_filename

ALLOWED_EXTENSIONS = {
    "png", "jpg", "jpeg", "gif", "webp",
    "pdf", "txt", "md", "csv", "json",
    "doc", "docx", "xls", "xlsx", "ppt", "pptx", "zip",
}
BLOCKED_EXTENSIONS = {"svg", "html", "htm", "xhtml", "js", "mjs", "exe", "bat", "cmd", "sh", "ps1", "php", "py", "msi", "dll"}


def upload_root():
    return os.path.abspath(current_app.config["UPLOAD_FOLDER"])


def extension_of(filename):
    return filename.rsplit(".", 1)[1].lower() if "." in filename else ""


def validate_upload(filename, size_bytes):
    original = secure_filename(os.path.basename(filename or ""))
    if not original or len(original) > 200:
        raise ValueError("A valid file name is required.")
    ext = extension_of(original)
    if not ext or ext in BLOCKED_EXTENSIONS or ext not in ALLOWED_EXTENSIONS:
        raise ValueError("This file type is not allowed.")
    if size_bytes is not None and size_bytes > current_app.config["MAX_CONTENT_LENGTH"]:
        raise ValueError("The file is too large.")
    return original, ext


def save_upload(file_storage, workspace_id):
    """Store an upload under a random name outside static/. Returns metadata."""
    if file_storage is None or not getattr(file_storage, "filename", ""):
        raise ValueError("No file selected.")
    original = secure_filename(os.path.basename(file_storage.filename))
    ext = extension_of(original)
    if not ext or ext in BLOCKED_EXTENSIONS or ext not in ALLOWED_EXTENSIONS:
        raise ValueError("This file type is not allowed.")

    max_bytes = current_app.config["MAX_CONTENT_LENGTH"]
    key = f"ws{int(workspace_id)}/{uuid.uuid4().hex}.{ext}"
    root = upload_root()
    full_path = safe_join_upload(key)
    os.makedirs(os.path.dirname(full_path), exist_ok=True)
    written = 0
    try:
        with open(full_path, "wb") as target:
            while True:
                chunk = file_storage.stream.read(64 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    raise ValueError("The file is too large.")
                target.write(chunk)
    except Exception:
        try:
            os.remove(full_path)
        except OSError:
            pass
        raise
    if written == 0:
        try:
            os.remove(full_path)
        except OSError:
            pass
        raise ValueError("The file is empty.")
    content_type = mimetypes.guess_type(original)[0] or "application/octet-stream"
    return {
        "filename": original[:255],
        "file_path": key,
        "size_bytes": written,
        "content_type": content_type[:120],
    }


def safe_join_upload(key):
    """Resolve a stored upload key inside UPLOAD_FOLDER; blocks path traversal."""
    if not key or key.startswith("/") or key.startswith("\\") or ".." in key.replace("\\", "/").split("/"):
        raise ValueError("Invalid file path.")
    root = upload_root()
    full_path = os.path.abspath(os.path.join(root, key.replace("\\", "/")))
    if os.path.commonpath([root, full_path]) != root:
        raise ValueError("Invalid file path.")
    return full_path


def delete_upload(key):
    try:
        path = safe_join_upload(key)
    except ValueError:
        return False
    if os.path.isfile(path):
        try:
            os.remove(path)
            return True
        except OSError:
            return False
    return False
