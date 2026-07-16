from __future__ import annotations

from pathlib import Path
from typing import Any

MAX_FIELD_CHARS = 800
MAX_ITEM_CHARS = 800
MAX_ITEMS = 20


def _clean(value: object, *, limit: int = MAX_FIELD_CHARS) -> str:
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    text = text.replace("\x00", "")
    text = "".join(ch if ch >= " " or ch in "\n\t" else " " for ch in text)
    if limit and len(text) > limit:
        return text[: limit - 3] + "..."
    return text


def _clean_items(values: object) -> list[str]:
    if not isinstance(values, list):
        return []
    cleaned: list[str] = []
    for value in values[:MAX_ITEMS]:
        item = _clean(value, limit=MAX_ITEM_CHARS)
        if item:
            cleaned.append(item)
    return cleaned


def format_topic_context_prompt(ctx: dict[str, Any] | None) -> str:
    """Render compact persistent topic metadata for the gateway prompt."""
    if not ctx:
        return ""

    lines = [
        "Telegram topic context (persistent, compact metadata; not chat history):",
    ]
    chat_name = _clean(ctx.get("chat_name"))
    topic_name = _clean(ctx.get("topic_name"))
    thread_id = _clean(ctx.get("thread_id"), limit=80)
    purpose = _clean(ctx.get("purpose"))
    workdir = _clean(ctx.get("workdir"), limit=500)

    if chat_name:
        lines.append(f"Group: {chat_name}")
    if topic_name:
        lines.append(f"Topic: {topic_name}")
    if thread_id:
        lines.append(f"Topic ID: {thread_id}")
    if purpose:
        lines.append(f"Purpose: {purpose}")
    if workdir:
        lines.append(
            f"Workdir: {workdir} (session working directory; project rules are loaded from here)"
        )

    facts = _clean_items(ctx.get("facts"))
    if facts:
        lines.append("Facts:")
        lines.extend(f"- {item}" for item in facts)

    open_loops = _clean_items(ctx.get("open_loops"))
    if open_loops:
        lines.append("Open loops:")
        lines.extend(f"- {item}" for item in open_loops)

    skills = _clean_items(ctx.get("skills"))
    if skills:
        lines.append("Topic-bound skills: " + ", ".join(skills))

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Pure, reusable parsing/normalization helpers.
#
# These have no gateway imports and do no DB I/O so a future CLI can import
# them directly. The slash handler routes its /context subcommands through
# them; keep them side-effect free.
# ---------------------------------------------------------------------------


def parse_title_subtitle(payload: str) -> tuple[str, str]:
    """Split a ``title :: subtitle`` payload on the first ``::``.

    Both halves are stripped. With no ``::`` the whole payload becomes the
    title and the subtitle is empty.
    """
    text = (payload or "").strip()
    if "::" in text:
        title, subtitle = text.split("::", 1)
        return title.strip(), subtitle.strip()
    return text, ""


def normalize_skills(raw: str) -> list[str]:
    """Parse a comma-separated skills list.

    Splits on commas, strips each item, drops empties, and de-duplicates
    while preserving first-seen order.
    """
    seen: set[str] = set()
    result: list[str] = []
    for item in (raw or "").split(","):
        name = item.strip()
        if not name or name in seen:
            continue
        seen.add(name)
        result.append(name)
    return result


def resolve_workdir(raw: str) -> tuple[str | None, str | None]:
    """Validate a workdir path argument.

    Returns ``(resolved_path, None)`` on success or ``(None, error_message)``
    on failure. Expands ``~``, requires an absolute path, and requires the
    directory to already exist. Error messages mirror the slash handler.
    """
    text = (raw or "").strip()
    path = Path(text).expanduser()
    if not path.is_absolute():
        return None, f"Workdir must be an absolute path (or start with ~). Got: {text}"
    if not path.is_dir():
        return None, f"Directory does not exist: {path}"
    return str(path), None


def render_topic_context_record(ctx: dict[str, Any] | None) -> str:
    """Render a stored topic-context row for the bare ``/context`` reply.

    Human-readable (distinct from the compact prompt form) — used when a row
    exists. Callers handle the "no row yet" case themselves.
    """
    lines = ["Persistent topic context for this Telegram topic:"]
    lines.append(f"Topic: {(ctx or {}).get('topic_name') or '—'}")
    lines.append(f"Purpose: {(ctx or {}).get('purpose') or '—'}")
    lines.append(f"Workdir: {(ctx or {}).get('workdir') or '—'}")
    facts = (ctx or {}).get("facts") or []
    if facts:
        lines.append("Facts:")
        lines.extend(f"- {fact}" for fact in facts)
    open_loops = (ctx or {}).get("open_loops") or []
    if open_loops:
        lines.append("Open loops:")
        lines.extend(f"- {loop}" for loop in open_loops)
    skills = (ctx or {}).get("skills") or []
    if skills:
        lines.append("Skills: " + ", ".join(skills))
    return "\n".join(lines)
