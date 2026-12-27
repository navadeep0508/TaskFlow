"""Provider-independent AI assistant.

Configuration is read from environment through the app config. AI output is
validated, and AI never writes project data by itself: routes generate a plan,
the user edits it, and a separate confirmed request saves it.
"""

import json
import logging
import re
import time
from datetime import date, datetime, timedelta

from flask import current_app, has_app_context

logger = logging.getLogger(__name__)

MAX_CONTEXT_CHARS = 12000


class AIUnavailable(RuntimeError):
    pass


class AIResponseError(RuntimeError):
    pass


def _extract_json(text):
    text = (text or "").strip()
    if not text:
        raise AIResponseError("The AI returned an empty response.")
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?", "", text).strip()
        text = re.sub(r"```$", "", text).strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except ValueError:
            pass
    raise AIResponseError("The AI returned an invalid response. Try again or edit the plan manually.")


class AIService:
    def __init__(self, provider="openrouter", api_key="", model="openai/gpt-4o-mini",
                 base_url="https://openrouter.ai/api/v1", timeout=30.0, max_retries=2):
        self.provider = (provider or "none").lower()
        self.api_key = api_key or ""
        self.model = model or "openai/gpt-4o-mini"
        self.base_url = base_url or "https://openrouter.ai/api/v1"
        self.timeout = float(timeout or 30)
        self.max_retries = max(0, int(max_retries or 0))
        self._cached_client = None

    @classmethod
    def from_config(cls, config):
        provider = (config.get("AI_PROVIDER") or "openrouter").lower()
        key = config.get("AI_API_KEY") or ""
        name = (config.get("AI_MODEL") or "openai/gpt-4o-mini")
        base_url = config.get("AI_BASE_URL") or "https://openrouter.ai/api/v1"
        if provider == "groq":
            base_url = base_url if "groq" in (base_url or "") else "https://api.groq.com/openai/v1"
            key = key or (config.get("GROQ_API_KEY") or "")
        elif provider == "openai":
            base_url = base_url if "openai.com" in (base_url or "") else "https://api.openai.com/v1"
            key = key or (config.get("OPENAI_API_KEY") or "")
        if provider in ("none", "disabled", ""):
            key = ""
        return cls(
            provider=provider,
            api_key=key,
            model=name,
            base_url=base_url,
            timeout=config.get("AI_TIMEOUT_SECONDS", 30),
            max_retries=config.get("AI_MAX_RETRIES", 2),
        )

    @property
    def configured(self):
        return bool(self.api_key) and self.provider not in ("none", "disabled", "")

    def _client(self):
        if self._cached_client is None:
            from openai import OpenAI

            self._cached_client = OpenAI(
                api_key=self.api_key,
                base_url=self.base_url,
                timeout=self.timeout,
                max_retries=0,
            )
        return self._cached_client

    def _chat(self, system, user, max_tokens=1800, json_mode=True):
        if not self.configured:
            raise AIUnavailable("AI is not configured. Add an OPENROUTER_API_KEY on the server to use AI features.")
        kwargs = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user[:MAX_CONTEXT_CHARS]},
            ],
            "temperature": 0.2,
            "max_tokens": max_tokens,
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if self.provider == "nvidia":
            # Nemotron reasoning models spend max_tokens inside reasoning_content unless disabled.
            kwargs["extra_body"] = {"chat_template_kwargs": {"enable_thinking": False}}
        last_error = None
        for attempt in range(self.max_retries + 1):
            try:
                response = self._client().chat.completions.create(**kwargs)
                return response.choices[0].message.content or ""
            except Exception as exc:  # provider errors must not leak keys or crash the app
                last_error = exc
                logger.warning("AI request failed (attempt %s/%s): %s", attempt + 1, self.max_retries + 1, type(exc).__name__)
                if attempt < self.max_retries:
                    time.sleep(min(0.4 * (2 ** attempt), 2.0))
        raise AIUnavailable("The AI provider is unavailable right now. Try again later.") from last_error

    def complete_json(self, system, user, max_tokens=1800):
        text = self._chat(system, user, max_tokens=max_tokens, json_mode=True)
        data = _extract_json(text)
        if not isinstance(data, (dict, list)):
            raise AIResponseError("The AI returned an unexpected structure.")
        return data

    def complete_text(self, system, user, max_tokens=1200):
        return self._chat(system, user, max_tokens=max_tokens, json_mode=False).strip()

    # ------------------------------------------------------------ plan builder
    def generate_plan(self, project_title, description, team, deadline=None, extra_context=None):
        team_payload = [
            {"id": member["id"], "name": member["name"], "skills": member.get("skills") or ""}
            for member in team
        ]
        deadline_text = deadline.isoformat() if isinstance(deadline, date) else (str(deadline) if deadline else "not set")
        prompt = (
            "Create a project plan as JSON.\n\n"
            f"Project: {project_title}\n"
            f"Description: {description or 'No description'}\n"
            f"Deadline: {deadline_text}\n"
            f"Team: {json.dumps(team_payload, ensure_ascii=False)}\n"
        )
        if extra_context:
            prompt += f"Additional context:\n{extra_context[:3000]}\n"
        prompt += (
            "\nReturn one JSON object with this exact shape:\n"
            '{"summary": "short plan summary", '
            '"milestones": [{"title": "...", "description": "...", "due_date": "YYYY-MM-DD or null"}], '
            '"tasks": [{"title": "...", "description": "...", "priority": "low|medium|high|urgent", '
            '"estimate_hours": number, "due_date": "YYYY-MM-DD or null", "assignees": [team member id], '
            '"labels": ["..."], "subtasks": ["..."], "depends_on": [index of an earlier task], '
            '"milestone_index": 0, "sprint_index": 0}], '
            '"sprints": [{"name": "...", "goal": "...", "start_date": "YYYY-MM-DD or null", '
            '"end_date": "YYYY-MM-DD or null", "task_indexes": [0, 1]}]}\n'
            "Rules: 8-20 tasks, realistic estimates, distribute work based on skills, "
            "dependencies only reference earlier task indexes, all dates must be on or before the deadline. "
            "Return JSON only."
        )
        raw = self.complete_json(
            "You are a careful project planner. Use only the supplied project context. Return JSON only.",
            prompt,
            max_tokens=2600,
        )
        return validate_plan(raw, team_ids={m["id"] for m in team}, deadline=deadline)

    # ------------------------------------------------------------- assistance
    def summarize_discussion(self, task_context_text):
        prompt = (
            "Summarize this task discussion. Use only the information given.\n"
            'Return JSON: {"summary": "3-5 sentence summary", "decisions": ["..."], "open_questions": ["..."], '
            '"next_steps": ["..."]}\n\n' + task_context_text
        )
        return self.complete_json(
            "You summarize project discussions precisely and never invent facts. Return JSON only.",
            prompt, max_tokens=900,
        )

    def project_progress_summary(self, project_context_text):
        prompt = (
            "Summarize the project progress from these real metrics. Never invent numbers.\n"
            'Return JSON: {"summary": "short paragraph", "highlights": ["..."], "risks": ["..."], "next_steps": ["..."]}\n\n'
            + project_context_text
        )
        return self.complete_json(
            "You write concise project status summaries grounded only in supplied data. Return JSON only.",
            prompt, max_tokens=900,
        )

    def risk_analysis(self, project_context_text):
        prompt = (
            "Identify overdue and at-risk work from these real project facts. Never invent data.\n"
            'Return JSON: {"summary": "...", "risks": [{"task": "identifier or title", "reason": "...", "suggestion": "..."}]}\n\n'
            + project_context_text
        )
        return self.complete_json(
            "You are a delivery risk analyst. Ground every claim in supplied data. Return JSON only.",
            prompt, max_tokens=1000,
        )

    def workload_suggestions(self, workload_context_text):
        prompt = (
            "Suggest workload balancing actions from these real capacity numbers. Never invent numbers.\n"
            'Return JSON: {"summary": "...", "suggestions": [{"from": "name or null", "to": "name or null", '
            '"task": "task title or null", "reason": "..."}]}\n\n' + workload_context_text
        )
        return self.complete_json(
            "You are an operations planner. Suggest only changes supported by supplied data. Return JSON only.",
            prompt, max_tokens=900,
        )

    def weekly_report(self, workspace_context_text):
        prompt = (
            "Write a weekly project report using only these real metrics.\n"
            'Return JSON: {"summary": "...", "accomplishments": ["..."], "risks": ["..."], "next_week": ["..."]}\n\n'
            + workspace_context_text
        )
        return self.complete_json(
            "You write factual weekly status reports using only supplied data. Return JSON only.",
            prompt, max_tokens=1100,
        )

    def answer_question(self, question, workspace_context_text):
        prompt = (
            "Answer the user's question using only the workspace data below. "
            "If the data does not contain the answer, say that you do not know.\n"
            'Return JSON: {"answer": "...", "sources": ["project names or task identifiers used"]}\n\n'
            f"Question: {question}\n\nWorkspace data:\n{workspace_context_text[:9000]}"
        )
        return self.complete_json(
            "You answer questions about project data. Never reveal data that is not in the supplied context. Return JSON only.",
            prompt, max_tokens=900,
        )


# ---------------------------------------------------------------- validation

PRIORITY_MAP = {
    "critical": "urgent", "urgent": "urgent", "highest": "urgent",
    "high": "high", "medium": "medium", "normal": "medium", "low": "low", "lowest": "low",
}


def _safe_date(value, deadline=None):
    if not value:
        return None
    if isinstance(value, (date, datetime)):
        parsed = value.date() if isinstance(value, datetime) else value
    else:
        try:
            parsed = datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
        except ValueError:
            return None
    if parsed.year < 2000 or parsed.year > 2100:
        return None
    if deadline and parsed > deadline:
        return deadline
    return parsed


def _safe_text(value, limit=2000):
    if value is None:
        return ""
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value)).strip()
    return text[:limit]


def _has_cycle(dependencies):
    """dependencies: dict index -> list of dependency indexes. Returns indexes that create cycles."""
    bad = set()
    for start in list(dependencies.keys()):
        stack = [start]
        seen = set()
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            for dep in dependencies.get(current, []):
                if dep == start:
                    bad.add(start)
                    break
                stack.append(dep)
        if start in bad:
            continue
    return bad


def _edge_creates_cycle(dependencies, source, target):
    """Adding source -> target is cyclic when target already reaches source."""
    stack = [target]
    seen = set()
    while stack:
        current = stack.pop()
        if current == source:
            return True
        if current in seen:
            continue
        seen.add(current)
        stack.extend(dependencies.get(current, []))
    return False


def validate_plan(raw, team_ids=None, deadline=None):
    """Validate and normalise AI plan output. Raises AIResponseError on bad structure."""
    if isinstance(raw, list):
        raw = {"tasks": raw}
    if not isinstance(raw, dict):
        raise AIResponseError("The AI returned an unexpected plan format.")
    for key in ("tasks", "plan", "project_plan"):
        if key in raw and isinstance(raw[key], list) and key != "tasks":
            raw = {"tasks": raw[key], "milestones": raw.get("milestones", []), "sprints": raw.get("sprints", [])}
            break
    raw_tasks = raw.get("tasks")
    if not isinstance(raw_tasks, list) or not raw_tasks:
        raise AIResponseError("The AI plan did not include any tasks.")

    team_ids = {str(t) for t in (team_ids or [])}
    date_deadline = _safe_date(deadline)
    if isinstance(deadline, datetime):
        date_deadline = deadline.date()

    raw_milestones = raw.get("milestones") if isinstance(raw.get("milestones"), list) else []
    milestones = []
    for item in raw_milestones[:20]:
        if isinstance(item, str):
            item = {"title": item}
        if not isinstance(item, dict):
            continue
        title = _safe_text(item.get("title"), 160)
        if not title:
            continue
        milestones.append({
            "title": title,
            "description": _safe_text(item.get("description"), 1000),
            "due_date": _safe_date(item.get("due_date"), date_deadline).isoformat() if _safe_date(item.get("due_date"), date_deadline) else None,
        })

    tasks = []
    for index, item in enumerate(raw_tasks[:60]):
        if isinstance(item, str):
            item = {"title": item}
        if not isinstance(item, dict):
            continue
        title = _safe_text(item.get("title"), 200)
        if not title:
            continue
        priority = PRIORITY_MAP.get(str(item.get("priority", "medium")).strip().lower(), "medium")
        try:
            estimate = float(item.get("estimate_hours"))
            estimate = max(0.0, min(500.0, round(estimate, 1)))
            if estimate == 0:
                estimate = 0.5
        except (TypeError, ValueError):
            estimate = None
        assignees = []
        raw_assignees = item.get("assignees")
        if raw_assignees is None and item.get("assigned_to") not in (None, ""):
            raw_assignees = [item.get("assigned_to")]
        if isinstance(raw_assignees, (list, tuple)):
            for raw_id in raw_assignees:
                sid = str(raw_id)
                if sid in team_ids and int(raw_id) not in assignees:
                    try:
                        assignees.append(int(raw_id))
                    except (TypeError, ValueError):
                        continue
        labels = []
        raw_labels = item.get("labels")
        if isinstance(raw_labels, (list, tuple)):
            for label in raw_labels[:8]:
                name = _safe_text(label, 50)
                if name and name not in labels:
                    labels.append(name)
        subtasks = []
        raw_subtasks = item.get("subtasks")
        if isinstance(raw_subtasks, (list, tuple)):
            for sub in raw_subtasks[:15]:
                if isinstance(sub, dict):
                    sub = sub.get("title")
                title_text = _safe_text(sub, 200)
                if title_text:
                    subtasks.append(title_text)
        depends_on = []
        raw_deps = item.get("depends_on")
        if isinstance(raw_deps, (list, tuple)):
            for raw_dep in raw_deps:
                try:
                    dep_index = int(raw_dep)
                except (TypeError, ValueError):
                    continue
                if 0 <= dep_index < len(tasks) and dep_index != index and dep_index not in depends_on:
                    depends_on.append(dep_index)
        due = _safe_date(item.get("due_date"), date_deadline)
        milestone_index = item.get("milestone_index")
        try:
            milestone_index = int(milestone_index) if milestone_index is not None else None
        except (TypeError, ValueError):
            milestone_index = None
        if milestone_index is not None and not (0 <= milestone_index < len(milestones)):
            milestone_index = None
        sprint_index = item.get("sprint_index")
        try:
            sprint_index = int(sprint_index) if sprint_index is not None else None
        except (TypeError, ValueError):
            sprint_index = None
        tasks.append({
            "index": index,
            "title": title,
            "description": _safe_text(item.get("description"), 4000),
            "priority": priority,
            "estimate_hours": estimate,
            "due_date": due.isoformat() if due else None,
            "assignees": assignees,
            "labels": labels,
            "subtasks": subtasks,
            "depends_on": depends_on,
            "milestone_index": milestone_index,
            "sprint_index": sprint_index,
        })

    if not tasks:
        raise AIResponseError("The AI plan did not include any usable tasks.")

    # Remove dependency edges that would create a cycle (sequential validation).
    dependency_map = {index: [] for index in range(len(tasks))}
    for task in tasks:
        kept = []
        for dep_index in task["depends_on"]:
            if _edge_creates_cycle(dependency_map, task["index"], dep_index):
                continue
            kept.append(dep_index)
            dependency_map[task["index"]].append(dep_index)
        task["depends_on"] = kept

    task_count = len(tasks)
    raw_sprints = raw.get("sprints") if isinstance(raw.get("sprints"), list) else []
    sprints = []
    for index, item in enumerate(raw_sprints[:12]):
        if not isinstance(item, dict):
            continue
        name = _safe_text(item.get("name"), 120) or f"Sprint {index + 1}"
        task_indexes = []
        raw_indexes = item.get("task_indexes")
        if isinstance(raw_indexes, (list, tuple)):
            for raw_idx in raw_indexes[:task_count]:
                try:
                    idx = int(raw_idx)
                except (TypeError, ValueError):
                    continue
                if 0 <= idx < task_count and idx not in task_indexes:
                    task_indexes.append(idx)
        start = _safe_date(item.get("start_date"), date_deadline)
        end = _safe_date(item.get("end_date"), date_deadline)
        if start and end and start > end:
            start, end = end, start
        sprints.append({
            "name": name,
            "goal": _safe_text(item.get("goal"), 1000),
            "start_date": start.isoformat() if start else None,
            "end_date": end.isoformat() if end else None,
            "task_indexes": task_indexes,
        })

    return {
        "summary": _safe_text(raw.get("summary"), 2000),
        "milestones": milestones,
        "tasks": tasks,
        "sprints": sprints,
    }


def save_approved_plan(workspace, project, plan, actor):
    """Persist a validated, user-approved plan. Returns counts."""
    from database import db
    from models.agile import Sprint
    from models.project import Milestone
    from models.task import Task
    from services.audit import log_activity, log_audit
    from services.task_service import create_task, workspace_member_ids
    from utils.parsing import parse_date

    if project.workspace_id != workspace.id:
        raise AIResponseError("Project does not belong to this workspace.")
    member_ids = workspace_member_ids(workspace.id)
    normalized = validate_plan(plan, team_ids=member_ids)

    created_milestones = []
    for item in normalized["milestones"]:
        milestone = Milestone(
            project_id=project.id,
            title=item["title"],
            description=item["description"] or None,
            due_date=parse_date(item["due_date"]) if item["due_date"] else None,
            created_by=actor.id,
        )
        db.session.add(milestone)
        created_milestones.append(milestone)
    db.session.flush()

    created_sprints = []
    for item in normalized["sprints"]:
        sprint = Sprint(
            workspace_id=workspace.id,
            project_id=project.id,
            name=item["name"],
            goal=item["goal"] or None,
            start_date=parse_date(item["start_date"]) if item["start_date"] else None,
            end_date=parse_date(item["end_date"]) if item["end_date"] else None,
        )
        db.session.add(sprint)
        created_sprints.append(sprint)
    db.session.flush()

    created_tasks = []
    index_map = {}
    for item in normalized["tasks"]:
        data = {
            "title": item["title"],
            "description": item["description"] or None,
            "priority": item["priority"],
            "estimate_hours": item["estimate_hours"],
            "due_date": item["due_date"],
            "assignees": item["assignees"],
            "labels": item["labels"],
            "milestone_id": created_milestones[item["milestone_index"]].id if item["milestone_index"] is not None else None,
            "sprint_id": created_sprints[item["sprint_index"]].id if item["sprint_index"] is not None and item["sprint_index"] < len(created_sprints) else None,
        }
        task = create_task(workspace, project, data, actor, commit=False, notify_assignees=False)
        if item["milestone_index"] is not None and created_milestones[item["milestone_index"]]:
            created_milestones[item["milestone_index"]].tasks.append(task)  # no-op safeguard; FK already set
        for sub_title in item["subtasks"]:
            sub = create_task(
                workspace, project,
                {"title": sub_title, "parent_id": task.id, "priority": item["priority"],
                 "assignees": item["assignees"], "milestone_id": data["milestone_id"]},
                actor, commit=False, notify_assignees=False,
            )
            if item["sprint_index"] is not None and data["sprint_id"]:
                sub.sprint_id = data["sprint_id"]
        index_map[item["index"]] = task
        created_tasks.append(task)

    for item in normalized["tasks"]:
        task = index_map[item["index"]]
        for dep_index in item["depends_on"]:
            dependency = index_map.get(dep_index)
            if dependency is not None and dependency not in task.dependencies:
                task.dependencies.append(dependency)

    # Original task count excludes subtasks
    log_audit(workspace.id, actor.id, "project", project.id, "ai.plan.saved",
              f"{len(created_tasks)} tasks, {len(created_milestones)} milestones")
    log_activity(workspace.id, project.id, None, actor.id, "ai.plan_saved",
                 f"{actor.name} saved an AI-assisted plan with {len(created_tasks)} tasks")
    db.session.commit()
    return {
        "tasks": len(created_tasks),
        "milestones": len(created_milestones),
        "sprints": len(created_sprints),
    }


def _truncate(text, limit=1000):
    return (text or "")[:limit]


def task_context_text(task, max_comments=30):
    comments = [c for c in task.comments][-max_comments:]
    lines = [
        f"Task: {task.identifier or task.id} - {task.title}",
        f"Project: {task.project.title}",
        f"Status: {task.status} ({task.status_category}); Priority: {task.priority}",
        f"Due: {task.due_date.isoformat() if task.due_date else 'none'}; Estimate hours: {task.estimate_hours}",
        f"Assignees: {', '.join(a.name for a in task.assignees) or 'none'}",
        f"Labels: {', '.join(l.name for l in task.labels) or 'none'}",
        f"Description: {_truncate(task.description, 1500) or 'none'}",
        f"Blocked by: {', '.join(d.identifier or str(d.id) for d in task.dependencies if not d.is_done) or 'none'}",
        "Discussion:",
    ]
    for comment in comments:
        author = comment.author.name if comment.author else "Unknown"
        lines.append(f"- {author} ({comment.created_at.strftime('%Y-%m-%d %H:%M')}): {_truncate(comment.body, 500)}")
    if not comments:
        lines.append("- No comments yet.")
    return "\n".join(lines)


def project_context_text(project, dashboard):
    lines = [
        f"Project: {project.title} (key {project.key})",
        f"Status: {project.status}; Priority: {project.priority}; Health: {dashboard['health']['label']}",
        f"Deadline: {project.deadline.isoformat() if project.deadline else 'none'}; Start: {project.start_date.isoformat() if project.start_date else 'none'}",
        f"Progress: {dashboard['progress_percent']}% ({dashboard['done_tasks']} of {dashboard['total_tasks']} tasks done)",
        f"Overdue tasks: {dashboard['overdue_count']}; Open tasks: {dashboard['open_tasks']}",
        f"Estimate hours: {dashboard['estimate_hours']}; Logged hours: {dashboard['actual_hours']}",
        "Tasks by status: " + ", ".join(f"{row['name']}={row['count']}" for row in dashboard["by_status"]),
        "Overdue tasks: " + ("; ".join(
            f"{t.identifier or t.id} {t.title} (due {t.due_date.strftime('%Y-%m-%d')}, assignee {t.assignee.name if t.assignee else 'none'})"
            for t in dashboard["overdue_tasks"][:15]
        ) or "none"),
        "Upcoming tasks: " + ("; ".join(
            f"{t.identifier or t.id} {t.title} (due {t.due_date.strftime('%Y-%m-%d')})"
            for t in dashboard["upcoming_tasks"][:10]
        ) or "none"),
        "Milestones: " + ("; ".join(
            f"{m['milestone'].title} ({m['progress']}%, due {m['milestone'].due_date.isoformat() if m['milestone'].due_date else 'none'})"
            for m in dashboard["milestones"]
        ) or "none"),
        "Team contribution: " + ("; ".join(
            f"{r['name']}: open={r['open']}, done={r['done']}, logged_hours={r.get('logged_hours', 0)}"
            for r in dashboard["contribution"]
        ) or "none"),
    ]
    return "\n".join(lines)


def workspace_context_text(workspace, dashboard, reports=None):
    lines = [
        f"Workspace: {workspace.name}",
        f"Projects: {dashboard['project_count']} total, {dashboard['active_project_count']} active, {dashboard['completed_project_count']} completed",
        f"Tasks: {dashboard['task_count']} total, {dashboard['completed_count']} completed, {dashboard['pending_count']} open, {dashboard['overdue_count']} overdue",
        "Projects: " + ("; ".join(
            f"{card['project'].title} [{card['project'].status}] progress={card['progress']}% health={card['health']['label']}"
            for card in dashboard["project_cards"][:25]
        ) or "none"),
        "Upcoming tasks: " + ("; ".join(
            f"{t.identifier or t.id} {t.title} (due {t.due_date.strftime('%Y-%m-%d')}, project {t.project.title})"
            for t in dashboard["upcoming"][:12]
        ) or "none"),
        "Workload: " + ("; ".join(
            f"{m['name']}: open={m['open_tasks']}, overdue={m['overdue_tasks']}, estimate_h={m['estimate_hours']}, logged_h={m['logged_hours']}, capacity_h={m['capacity_hours']}, load={m['load']}"
            for m in dashboard["workload"]
        ) or "none"),
    ]
    if reports:
        lines.append("Project completion: " + ("; ".join(
            f"{row['project'].title}: {row['done']}/{row['total']} done, overdue={row['overdue']}, health={row['health']['label']}"
            for row in reports["project_completion"][:20]
        ) or "none"))
        if reports.get("velocity"):
            lines.append("Sprint velocity: " + "; ".join(
                f"{v['name']}: {v['completed_points']}/{v['total_points']} points" for v in reports["velocity"][-5:]
            ))
    return "\n".join(lines)


def get_ai_service():
    if has_app_context() and "ai_service" in current_app.extensions:
        return current_app.extensions["ai_service"]
    return AIService(provider="none", api_key="")
