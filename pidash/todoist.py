"""Zero-dependency Todoist API v1 client with offline disk cache and demo tasks."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any

from .cache import load_json_cache, save_json_cache
from .config import TodoistConfig
from .models import TodoistSnapshot, TodoistTask

TODOIST_API_BASE = "https://api.todoist.com/api/v1"
USER_AGENT = "pidash/0.1 (+https://github.com/nweiler/pidash)"
CACHE_FILE = "todoist_cache.json"


def _parse_due_date(due_obj: Any) -> date | None:
    if not isinstance(due_obj, dict):
        return None
    raw = due_obj.get("date")
    if not isinstance(raw, str) or len(raw) < 10:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def _format_due_label(due_d: date | None, today: date) -> tuple[str, bool]:
    """Return (short_label, is_overdue) for a task's due date."""
    if due_d is None:
        return "", False
    if due_d < today:
        return "Overdue", True
    if due_d == today:
        return "Today", False
    if due_d == today + timedelta(days=1):
        return "Tomorrow", False
    return due_d.strftime("%b %d").replace(" 0", " "), False


def parse_todoist_tasks(
    items: list[dict[str, Any]],
    today: date,
    max_tasks: int = 12,
) -> tuple[TodoistTask, ...]:
    """Normalize and sort raw Todoist API v1 task dicts into TodoistTask objects."""
    parsed: list[tuple[int, date, int, int, TodoistTask]] = []
    far_future = date(9999, 12, 31)

    for idx, raw in enumerate(items):
        if not isinstance(raw, dict):
            continue
        if raw.get("checked") is True or raw.get("is_completed") is True:
            continue
        content = str(raw.get("content", "")).strip()
        if not content:
            continue
        task_id = str(raw.get("id", f"task-{idx}"))
        try:
            priority = max(1, min(4, int(raw.get("priority", 1))))
        except (TypeError, ValueError):
            priority = 1
        due_d = _parse_due_date(raw.get("due"))
        due_label, is_overdue = _format_due_label(due_d, today)
        task = TodoistTask(
            id=task_id,
            content=content,
            priority=priority,
            due_date=due_d,
            due_label=due_label,
            is_overdue=is_overdue,
        )
        # Sort: overdue first, then earliest due date, then highest priority (4 -> 1), then API order
        sort_overdue = 0 if is_overdue else 1
        sort_due = due_d if due_d is not None else far_future
        parsed.append((sort_overdue, sort_due, -priority, idx, task))

    parsed.sort(key=lambda t: (t[0], t[1], t[2], t[3]))
    return tuple(item[4] for item in parsed[: max(1, max_tasks)])


def _fetch_api_page(url: str, api_token: str, timeout: float = 12.0) -> tuple[list[dict[str, Any]], str | None]:
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {api_token}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)], None
    if isinstance(data, dict):
        results = data.get("results", [])
        next_cursor = data.get("next_cursor")
        return (
            [x for x in results if isinstance(x, dict)] if isinstance(results, list) else [],
            str(next_cursor) if next_cursor else None,
        )
    return [], None


def fetch_todoist_tasks(
    cfg: TodoistConfig,
    tz: tzinfo,
    cache_dir: Path,
    now: datetime | None = None,
) -> TodoistSnapshot:
    """Fetch active Todoist tasks via API v1 (with offline cache fallback)."""
    now_dt = now or datetime.now(tz)
    today = now_dt.date()
    token = cfg.api_token.strip()
    if not token:
        return TodoistSnapshot(fetched_at=now_dt, tasks=(), stale=False, error=None)

    query = cfg.filter.strip()
    collected: list[dict[str, Any]] = []
    cursor: str | None = None
    max_pages = 5

    try:
        for _ in range(max_pages):
            if query:
                params: dict[str, str] = {"query": query}
                if cursor:
                    params["cursor"] = cursor
                url = f"{TODOIST_API_BASE}/tasks/filter?{urllib.parse.urlencode(params)}"
            else:
                params = {}
                if cursor:
                    params["cursor"] = cursor
                qs = f"?{urllib.parse.urlencode(params)}" if params else ""
                url = f"{TODOIST_API_BASE}/tasks{qs}"

            page_items, cursor = _fetch_api_page(url, token)
            collected.extend(page_items)
            if not cursor or len(collected) >= max(cfg.max_tasks * 3, 100):
                break

        tasks = parse_todoist_tasks(collected, today=today, max_tasks=cfg.max_tasks)
        save_json_cache(
            cache_dir,
            CACHE_FILE,
            {
                "fetched_at": now_dt.isoformat(),
                "items": collected[:200],
            },
        )
        return TodoistSnapshot(fetched_at=now_dt, tasks=tasks, stale=False, error=None)
    except urllib.error.HTTPError as exc:
        err_msg = f"Todoist HTTP {exc.code}"
        if exc.code in (401, 403):
            err_msg = "Todoist token rejected (check api_token)"
        return _fallback_todoist_cache(cache_dir, today, cfg.max_tasks, now_dt, err_msg)
    except Exception as exc:
        return _fallback_todoist_cache(cache_dir, today, cfg.max_tasks, now_dt, f"Todoist error: {exc}")


def _fallback_todoist_cache(
    cache_dir: Path,
    today: date,
    max_tasks: int,
    now_dt: datetime,
    error_msg: str,
) -> TodoistSnapshot:
    cached = load_json_cache(cache_dir, CACHE_FILE)
    if cached and isinstance(cached.get("items"), list):
        try:
            fetched_at = datetime.fromisoformat(str(cached["fetched_at"]))
        except (KeyError, ValueError):
            fetched_at = now_dt
        tasks = parse_todoist_tasks(cached["items"], today=today, max_tasks=max_tasks)
        return TodoistSnapshot(fetched_at=fetched_at, tasks=tasks, stale=True, error=error_msg)
    return TodoistSnapshot(fetched_at=now_dt, tasks=(), stale=True, error=error_msg)


def make_demo_todoist(tz: tzinfo, now: datetime | None = None) -> TodoistSnapshot:
    """Return realistic sample Todoist tasks for --demo mode."""
    now_dt = now or datetime.now(tz)
    today = now_dt.date()
    return TodoistSnapshot(
        fetched_at=now_dt,
        tasks=(
            TodoistTask("demo-1", "Morning vitamins & meds", priority=4, due_date=today, due_label="Today", is_overdue=False),
            TodoistTask("demo-2", "Start laundry wash", priority=2, due_date=today, due_label="Today", is_overdue=False),
            TodoistTask("demo-3", "Review YNAB budget", priority=3, due_date=today, due_label="Today", is_overdue=False),
            TodoistTask("demo-4", "Give the dog a bath", priority=1, due_date=today, due_label="Today", is_overdue=False),
            TodoistTask("demo-5", "Plan dinners for the week", priority=2, due_date=today, due_label="Today", is_overdue=False),
            TodoistTask("demo-6", "Pick up groceries", priority=1, due_date=today + timedelta(days=1), due_label="Tomorrow", is_overdue=False),
        ),
        stale=False,
        error=None,
    )
