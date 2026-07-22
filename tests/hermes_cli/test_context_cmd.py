"""Tests for ``hermes context`` (show/set/clear).

Drives the implementation functions directly against a real SQLite state DB
in an isolated ``HERMES_HOME`` (consistent with the sibling config tests).
"""

import argparse
import json
import os
from unittest.mock import patch

import pytest

from hermes_cli.context_cmd import (
    cmd_context_clear,
    cmd_context_set,
    cmd_context_show,
)


@pytest.fixture(autouse=True)
def _isolated_hermes_home(tmp_path):
    """Point HERMES_HOME at a temp dir so tests never touch the real state DB."""
    with patch.dict(os.environ, {"HERMES_HOME": str(tmp_path)}):
        yield tmp_path


def _args(**kwargs):
    base = {
        "platform": "telegram",
        "chat_id": "100",
        "thread_id": "5",
        "profile": "default",
        "json": False,
        "title": None,
        "subtitle": None,
        "skills": None,
        "clear_skills": False,
        "workdir": None,
        "clear_workdir": False,
        "sync_telegram": False,
        "emoji": None,
        "context_command": None,
    }
    base.update(kwargs)
    return argparse.Namespace(**base)


def _read_row(tmp_path, **ident):
    """Read the row straight from a second SessionDB pointed at the same file."""
    from hermes_state import SessionDB

    sel = {
        "platform": "telegram",
        "chat_id": "100",
        "thread_id": "5",
        "profile": "default",
    }
    sel.update(ident)
    db = SessionDB(db_path=tmp_path / "state.db")
    try:
        return db.get_gateway_topic_context(**sel)
    finally:
        db.close()


# ---------------------------------------------------------------------------
# set
# ---------------------------------------------------------------------------


def test_set_creates_row_with_all_fields(_isolated_hermes_home, tmp_path):
    workdir = str(tmp_path)
    cmd_context_set(
        _args(
            title="Deploy",
            subtitle="ship the release",
            skills="alpha, beta, alpha",  # dedup preserves order
            workdir=workdir,
        )
    )
    row = _read_row(_isolated_hermes_home)
    assert row is not None
    assert row["topic_name"] == "Deploy"
    assert row["purpose"] == "ship the release"
    assert row["skills"] == ["alpha", "beta"]
    assert row["workdir"] == workdir


def test_partial_set_preserves_omitted_fields(_isolated_hermes_home, tmp_path):
    cmd_context_set(_args(title="Deploy", subtitle="ship", skills="a,b", workdir=str(tmp_path)))
    # Second set touches only the subtitle.
    cmd_context_set(_args(subtitle="new purpose"))
    row = _read_row(_isolated_hermes_home)
    assert row["topic_name"] == "Deploy"
    assert row["purpose"] == "new purpose"
    assert row["skills"] == ["a", "b"]
    assert row["workdir"] == str(tmp_path)


def test_clear_skills_empties_list_but_keeps_title(_isolated_hermes_home):
    cmd_context_set(_args(title="Keep", skills="a,b"))
    cmd_context_set(_args(clear_skills=True))
    row = _read_row(_isolated_hermes_home)
    assert row["skills"] == []
    assert row["topic_name"] == "Keep"


def test_clear_workdir_nulls_workdir(_isolated_hermes_home, tmp_path):
    cmd_context_set(_args(title="T", workdir=str(tmp_path)))
    cmd_context_set(_args(clear_workdir=True))
    row = _read_row(_isolated_hermes_home)
    assert row["workdir"] is None
    assert row["topic_name"] == "T"


def test_set_with_no_flags_exits(_isolated_hermes_home):
    with pytest.raises(SystemExit):
        cmd_context_set(_args())


def test_set_relative_workdir_exits(_isolated_hermes_home):
    with pytest.raises(SystemExit):
        cmd_context_set(_args(workdir="relative/path"))


def test_set_missing_workdir_dir_exits(_isolated_hermes_home, tmp_path):
    missing = str(tmp_path / "does-not-exist")
    with pytest.raises(SystemExit):
        cmd_context_set(_args(workdir=missing))


def test_set_skills_and_clear_skills_conflict_exits(_isolated_hermes_home):
    with pytest.raises(SystemExit):
        cmd_context_set(_args(skills="a", clear_skills=True))


def test_sync_telegram_uses_saved_title_and_emoji(_isolated_hermes_home, capsys):
    telegram_result = {
        "synced": True,
        "title": "Home Assistant",
        "emoji": "🏠",
        "icon_custom_emoji_id": "icon-1",
    }
    with patch(
        "hermes_cli.context_cmd._sync_telegram_topic",
        return_value=telegram_result,
    ) as sync:
        cmd_context_set(
            _args(
                title="Home Assistant",
                emoji="🏠",
                json=True,
            )
        )

    payload = json.loads(capsys.readouterr().out)
    assert payload["topic_name"] == "Home Assistant"
    assert payload["telegram_sync"] == telegram_result
    sync.assert_called_once_with(
        chat_id="100",
        thread_id="5",
        title="Home Assistant",
        emoji="🏠",
    )


def test_sync_telegram_can_reuse_existing_title(_isolated_hermes_home, capsys):
    cmd_context_set(_args(title="Existing"))
    capsys.readouterr()
    with patch(
        "hermes_cli.context_cmd._sync_telegram_topic",
        return_value={"synced": True, "title": "Existing", "emoji": None},
    ) as sync:
        cmd_context_set(_args(sync_telegram=True))
    sync.assert_called_once_with(
        chat_id="100",
        thread_id="5",
        title="Existing",
        emoji=None,
    )


def test_sync_telegram_rejects_other_platform(_isolated_hermes_home):
    with pytest.raises(SystemExit):
        cmd_context_set(_args(platform="discord", title="No", sync_telegram=True))


# ---------------------------------------------------------------------------
# show
# ---------------------------------------------------------------------------


def test_show_missing_row_human(_isolated_hermes_home, capsys):
    cmd_context_show(_args())
    out = capsys.readouterr().out
    assert "No persistent context" in out


def test_show_missing_row_json_null(_isolated_hermes_home, capsys):
    cmd_context_show(_args(json=True))
    out = capsys.readouterr().out
    assert json.loads(out) is None


def test_show_existing_row_json(_isolated_hermes_home, capsys):
    cmd_context_set(_args(title="Deploy", subtitle="ship", skills="a,b"))
    capsys.readouterr()  # drain the setup output
    cmd_context_show(_args(json=True))
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert payload["topic_name"] == "Deploy"
    assert payload["purpose"] == "ship"
    assert payload["skills"] == ["a", "b"]


def test_show_existing_row_human(_isolated_hermes_home, capsys):
    cmd_context_set(_args(title="Deploy", subtitle="ship"))
    capsys.readouterr()  # drain the setup output
    cmd_context_show(_args())
    out = capsys.readouterr().out
    assert "Deploy" in out
    assert "ship" in out


# ---------------------------------------------------------------------------
# set --json
# ---------------------------------------------------------------------------


def test_set_json_returns_saved_row(_isolated_hermes_home, capsys):
    cmd_context_set(_args(title="Deploy", subtitle="ship", json=True))
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert payload["topic_name"] == "Deploy"
    assert payload["purpose"] == "ship"


# ---------------------------------------------------------------------------
# clear
# ---------------------------------------------------------------------------


def test_clear_deletes_existing_row(_isolated_hermes_home, capsys):
    cmd_context_set(_args(title="Deploy"))
    capsys.readouterr()  # drain the setup output
    cmd_context_clear(_args(json=True))
    out = capsys.readouterr().out
    assert json.loads(out) == {"deleted": True}
    assert _read_row(_isolated_hermes_home) is None


def test_clear_missing_row_reports_false(_isolated_hermes_home, capsys):
    cmd_context_clear(_args(json=True))
    out = capsys.readouterr().out
    assert json.loads(out) == {"deleted": False}


def test_clear_human_output(_isolated_hermes_home, capsys):
    cmd_context_set(_args(title="Deploy"))
    capsys.readouterr()  # drain the setup output
    cmd_context_clear(_args())
    out = capsys.readouterr().out
    assert "Cleared persistent context" in out


# ---------------------------------------------------------------------------
# profile isolation
# ---------------------------------------------------------------------------


def _build_parser():
    from hermes_cli.context_cmd import cmd_context
    from hermes_cli.subcommands.context import build_context_parser

    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command")
    build_context_parser(subparsers, cmd_context=cmd_context)
    return parser


def test_parser_requires_identity(_isolated_hermes_home):
    parser = _build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["context", "show"])  # missing required selectors


def test_parser_rejects_skills_conflict(_isolated_hermes_home):
    parser = _build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(
            [
                "context", "set",
                "--platform", "telegram", "--chat-id", "1", "--thread-id", "2",
                "--skills", "a", "--clear-skills",
            ]
        )


def test_parser_rejects_workdir_conflict(_isolated_hermes_home):
    parser = _build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(
            [
                "context", "set",
                "--platform", "telegram", "--chat-id", "1", "--thread-id", "2",
                "--workdir", "/tmp", "--clear-workdir",
            ]
        )


def test_profiles_are_isolated(_isolated_hermes_home):
    cmd_context_set(_args(title="Default"))
    cmd_context_set(_args(title="Other", profile="other"))
    assert _read_row(_isolated_hermes_home)["topic_name"] == "Default"
    assert _read_row(_isolated_hermes_home, profile="other")["topic_name"] == "Other"
