"""``hermes context`` subcommand parser.

Builds the ``context show|set|clear`` argparse tree. The handler is injected
(dependency-injected from ``main.py``) so this module never imports ``main``.
Mirrors the sibling builders (e.g. ``config.py``).
"""

from __future__ import annotations

from typing import Callable


def _add_identity_args(parser) -> None:
    """Attach the required topic selector shared by every subcommand.

    Fail closed: all three selectors are required so a typo can never target
    the wrong topic (or, worse, every topic).
    """
    parser.add_argument("--platform", required=True, help="Gateway platform (e.g. telegram)")
    parser.add_argument("--chat-id", required=True, help="Chat/group id")
    parser.add_argument("--thread-id", required=True, help="Topic/thread id")
    parser.add_argument(
        "--profile",
        default="default",
        help="State profile (default: default)",
    )
    parser.add_argument("--json", action="store_true", help="Emit the row as JSON")


def build_context_parser(subparsers, *, cmd_context: Callable) -> None:
    """Attach the ``context`` subcommand to ``subparsers``."""
    # =========================================================================
    # context command
    # =========================================================================
    context_parser = subparsers.add_parser(
        "context",
        help="Inspect and edit persistent per-topic gateway context",
        description=(
            "Read and write the persistent context a gateway session shows in "
            "its prompt for one platform/chat/thread topic."
        ),
    )
    context_subparsers = context_parser.add_subparsers(dest="context_command")

    # context show
    show_parser = context_subparsers.add_parser(
        "show", help="Show the stored context for one topic"
    )
    _add_identity_args(show_parser)

    # context set
    set_parser = context_subparsers.add_parser(
        "set", help="Create or update the stored context for one topic"
    )
    _add_identity_args(set_parser)
    set_parser.add_argument("--title", help="Topic title (topic_name)")
    set_parser.add_argument("--subtitle", help="Topic purpose (subtitle)")
    set_parser.add_argument(
        "--sync-telegram",
        action="store_true",
        help="Also apply the effective title to the visible Telegram topic",
    )
    set_parser.add_argument(
        "--emoji",
        help=(
            "Telegram topic icon emoji (for example 🏠). Implies "
            "--sync-telegram and must be one of Telegram's allowed topic icons"
        ),
    )
    # --skills and --clear-skills are mutually exclusive; likewise workdir.
    skills_group = set_parser.add_mutually_exclusive_group()
    skills_group.add_argument(
        "--skills",
        help="Comma-separated topic-bound skills (replaces the existing list)",
    )
    skills_group.add_argument(
        "--clear-skills",
        action="store_true",
        help="Empty the topic-bound skills list",
    )
    workdir_group = set_parser.add_mutually_exclusive_group()
    workdir_group.add_argument(
        "--workdir",
        help="Absolute session working directory (must already exist)",
    )
    workdir_group.add_argument(
        "--clear-workdir",
        action="store_true",
        help="Clear the stored working directory",
    )

    # context clear
    clear_parser = context_subparsers.add_parser(
        "clear", help="Delete the stored context row for one topic"
    )
    _add_identity_args(clear_parser)

    context_parser.set_defaults(func=cmd_context)
