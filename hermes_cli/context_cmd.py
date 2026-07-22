"""``hermes context`` subcommand implementation.

Reads and writes the ``gateway_topic_contexts`` table so the persistent
per-topic context a Telegram gateway session shows in its prompt can also be
inspected and edited from the CLI. The gateway side (slash ``/context``
handler + prompt rendering) is already wired up; this module is the offline
counterpart used by operators and by the gateway agent itself.

Pure parsing/validation lives in ``gateway/topic_context.py`` and is reused
here verbatim (``resolve_workdir``, ``normalize_skills``,
``render_topic_context_record``) so the CLI and the slash handler cannot drift.

The three handlers (``cmd_context_show`` / ``cmd_context_set`` /
``cmd_context_clear``) follow the sibling-command style: they take an
``argparse.Namespace``, print to stdout, and ``sys.exit(1)`` on user error.
``cmd_context(args)`` dispatches on ``args.context_command``.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional


def _db_path() -> Path:
    """Resolve the state DB path fresh from the environment.

    Computed on every call (never cached at import) so a test or subprocess
    that sets ``HERMES_HOME`` after this module is imported still points at
    the right file.
    """
    from hermes_constants import get_hermes_home

    return get_hermes_home() / "state.db"


def _identity(args: Any) -> Dict[str, str]:
    """Extract the (platform, chat_id, thread_id, profile) selector."""
    return {
        "platform": str(getattr(args, "platform")),
        "chat_id": str(getattr(args, "chat_id")),
        "thread_id": str(getattr(args, "thread_id")),
        "profile": str(getattr(args, "profile", None) or "default"),
    }


def _print_json(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _emoji_key(value: str) -> str:
    """Normalize optional variation selectors for emoji matching."""
    return str(value or "").replace("\ufe0f", "").strip()


async def _edit_telegram_topic(
    *,
    chat_id: str,
    thread_id: str,
    title: str,
    emoji: Optional[str] = None,
) -> Dict[str, Any]:
    """Apply a context title/icon to the visible Telegram forum topic."""
    from hermes_cli.gateway import get_env_value

    token = get_env_value("TELEGRAM_BOT_TOKEN") or ""
    if not token.strip():
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not configured")

    try:
        from telegram import Bot
    except ImportError as exc:
        raise RuntimeError("Telegram support is not installed") from exc

    icon_custom_emoji_id: Optional[str] = None
    async with Bot(token=token) as bot:
        if emoji:
            wanted = _emoji_key(emoji)
            stickers = await bot.get_forum_topic_icon_stickers()
            for sticker in stickers:
                if _emoji_key(getattr(sticker, "emoji", "")) == wanted:
                    icon_custom_emoji_id = str(sticker.custom_emoji_id)
                    break
            if icon_custom_emoji_id is None:
                allowed = ", ".join(
                    dict.fromkeys(
                        str(getattr(sticker, "emoji", "")) for sticker in stickers
                    )
                )
                raise ValueError(
                    f"Telegram does not allow {emoji!r} as a topic icon. "
                    f"Allowed icons: {allowed}"
                )

        result = await bot.edit_forum_topic(
            chat_id=int(chat_id),
            message_thread_id=int(thread_id),
            name=title,
            icon_custom_emoji_id=icon_custom_emoji_id,
        )
    if result is not True:
        raise RuntimeError("Telegram editForumTopic did not return true")
    return {
        "synced": True,
        "title": title,
        "emoji": emoji,
        "icon_custom_emoji_id": icon_custom_emoji_id,
    }


def _sync_telegram_topic(**kwargs: Any) -> Dict[str, Any]:
    """Synchronous CLI wrapper around Telegram's async Bot API."""
    return asyncio.run(_edit_telegram_topic(**kwargs))


# ---------------------------------------------------------------------------
# show
# ---------------------------------------------------------------------------


def cmd_context_show(args: Any) -> None:
    """Print the stored context row for one topic (or a null/empty notice)."""
    from hermes_state import SessionDB

    ident = _identity(args)
    as_json = bool(getattr(args, "json", False))

    db_path = _db_path()
    ctx: Optional[Dict[str, Any]] = None
    # read_only refuses to init schema, so a not-yet-created DB would raise;
    # treat a missing file as simply "no row".
    if db_path.exists():
        db = SessionDB(db_path=db_path, read_only=True)
        try:
            ctx = db.get_gateway_topic_context(**ident)
        finally:
            db.close()

    if as_json:
        _print_json(ctx)
        return

    from gateway.topic_context import render_topic_context_record

    if ctx is None:
        print(
            "No persistent context stored for "
            f"{ident['platform']} chat {ident['chat_id']} thread {ident['thread_id']} "
            f"(profile {ident['profile']})."
        )
        return
    print(render_topic_context_record(ctx))


# ---------------------------------------------------------------------------
# set
# ---------------------------------------------------------------------------


def _save_context(
    *,
    ident: Dict[str, str],
    topic_name: Optional[str],
    purpose: Optional[str],
    skills: Optional[list],
    workdir_flag: bool,
    workdir: Optional[str],
) -> Dict[str, Any]:
    """Perform the write half of ``set`` as one logical operation.

    ``upsert_gateway_topic_context`` preserves omitted fields (COALESCE), so
    ``None`` for ``topic_name``/``purpose``/``skills`` means "leave as-is".
    The workdir setter is separate because only it can express clear-to-NULL;
    it runs only when a workdir flag was given. The final row is re-read after
    both writes so the returned record is authoritative.
    """
    from hermes_state import SessionDB

    db = SessionDB(db_path=_db_path())
    try:
        db.upsert_gateway_topic_context(
            **ident,
            topic_name=topic_name,
            purpose=purpose,
            skills=skills,
        )
        if workdir_flag:
            db.set_gateway_topic_context_workdir(**ident, workdir=workdir)
        row = db.get_gateway_topic_context(**ident)
    finally:
        db.close()
    if row is None:
        raise RuntimeError("failed to save gateway topic context")
    return row


def cmd_context_set(args: Any) -> None:
    """Create or update the stored context row for one topic."""
    from gateway.topic_context import normalize_skills, resolve_workdir

    ident = _identity(args)
    as_json = bool(getattr(args, "json", False))

    title = getattr(args, "title", None)
    subtitle = getattr(args, "subtitle", None)
    workdir_raw = getattr(args, "workdir", None)
    clear_workdir = bool(getattr(args, "clear_workdir", False))
    skills_raw = getattr(args, "skills", None)
    clear_skills = bool(getattr(args, "clear_skills", False))
    sync_telegram = bool(getattr(args, "sync_telegram", False))
    emoji = getattr(args, "emoji", None)
    if emoji is not None:
        sync_telegram = True

    # Require at least one mutating flag; a bare ``set`` is a usage error.
    if not any(
        [
            title is not None,
            subtitle is not None,
            workdir_raw is not None,
            clear_workdir,
            skills_raw is not None,
            clear_skills,
            sync_telegram,
        ]
    ):
        print(
            "Nothing to set. Provide at least one of --title, --subtitle, "
            "--workdir/--clear-workdir, --skills/--clear-skills, "
            "or --sync-telegram/--emoji."
        )
        sys.exit(1)

    # --title -> topic_name, --subtitle -> purpose. Omitted stays None so the
    # upsert preserves the existing value.
    topic_name = title if title is not None else None
    purpose = subtitle if subtitle is not None else None

    # Skills: explicit list replaces; --clear-skills empties; otherwise None
    # (preserve). Mutual exclusivity is enforced by argparse but guarded here
    # too for direct callers.
    if skills_raw is not None and clear_skills:
        print("--skills and --clear-skills are mutually exclusive.")
        sys.exit(1)
    if clear_skills:
        skills: Optional[list] = []
    elif skills_raw is not None:
        skills = normalize_skills(skills_raw)
    else:
        skills = None

    # Workdir: --workdir validates + sets; --clear-workdir nulls; otherwise
    # the setter is skipped entirely (preserve).
    if workdir_raw is not None and clear_workdir:
        print("--workdir and --clear-workdir are mutually exclusive.")
        sys.exit(1)
    workdir_flag = workdir_raw is not None or clear_workdir
    workdir: Optional[str] = None
    if workdir_raw is not None:
        resolved, err = resolve_workdir(workdir_raw)
        if err:
            print(err)
            sys.exit(1)
        workdir = resolved

    if sync_telegram and ident["platform"].lower() != "telegram":
        print("--sync-telegram and --emoji are only valid for platform telegram.")
        sys.exit(1)

    row = _save_context(
        ident=ident,
        topic_name=topic_name,
        purpose=purpose,
        skills=skills,
        workdir_flag=workdir_flag,
        workdir=workdir,
    )

    telegram_result: Optional[Dict[str, Any]] = None
    if sync_telegram:
        effective_title = str(row.get("topic_name") or "").strip()
        if not effective_title:
            print("Telegram sync needs --title or an existing stored topic title.")
            sys.exit(1)
        try:
            telegram_result = _sync_telegram_topic(
                chat_id=ident["chat_id"],
                thread_id=ident["thread_id"],
                title=effective_title,
                emoji=emoji,
            )
        except Exception as exc:
            print(f"Stored context, but Telegram topic sync failed: {exc}")
            sys.exit(1)

    if as_json:
        payload = dict(row)
        if telegram_result is not None:
            payload["telegram_sync"] = telegram_result
        _print_json(payload)
        return

    from gateway.topic_context import render_topic_context_record

    print(render_topic_context_record(row))
    if telegram_result is not None:
        icon = f" {telegram_result['emoji']}" if telegram_result.get("emoji") else ""
        print(f"Telegram topic synced:{icon} {telegram_result['title']}")


# ---------------------------------------------------------------------------
# clear
# ---------------------------------------------------------------------------


def cmd_context_clear(args: Any) -> None:
    """Delete the stored context row for one topic."""
    from hermes_state import SessionDB

    ident = _identity(args)
    as_json = bool(getattr(args, "json", False))

    db = SessionDB(db_path=_db_path())
    try:
        deleted = db.delete_gateway_topic_context(**ident)
    finally:
        db.close()

    if as_json:
        _print_json({"deleted": bool(deleted)})
        return

    if deleted:
        print(
            "Cleared persistent context for "
            f"{ident['platform']} chat {ident['chat_id']} thread {ident['thread_id']} "
            f"(profile {ident['profile']})."
        )
    else:
        print(
            "No persistent context to clear for "
            f"{ident['platform']} chat {ident['chat_id']} thread {ident['thread_id']} "
            f"(profile {ident['profile']})."
        )


# ---------------------------------------------------------------------------
# dispatcher
# ---------------------------------------------------------------------------


def cmd_context(args: Any) -> None:
    """Dispatch ``hermes context <show|set|clear>``."""
    subcmd = getattr(args, "context_command", None)
    if subcmd == "show":
        cmd_context_show(args)
    elif subcmd == "set":
        cmd_context_set(args)
    elif subcmd == "clear":
        cmd_context_clear(args)
    else:
        print("Usage: hermes context <show|set|clear> --platform ... --chat-id ... --thread-id ...")
        sys.exit(1)
