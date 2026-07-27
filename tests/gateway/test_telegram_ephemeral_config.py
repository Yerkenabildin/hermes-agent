"""Config parsing for Telegram private (ephemeral) interactions.

The feature is opt-in and lives entirely in ``platforms.telegram.extra.ephemeral``
— no new ``HERMES_*`` environment variable. Behavioural configuration belongs in
config.yaml, and an operator misconfiguring it must never crash the adapter or,
worse, silently leave a half-enabled state that could publish private content.
"""

import logging

import pytest

from gateway.config import Platform, PlatformConfig
from tests.gateway._plugin_adapter_loader import load_plugin_adapter

TelegramAdapter = load_plugin_adapter("telegram").TelegramAdapter


def _adapter(extra):
    """Build an adapter far enough to exercise the ephemeral config parser."""
    adapter = object.__new__(TelegramAdapter)
    adapter.platform = Platform.TELEGRAM
    adapter.config = PlatformConfig(enabled=True, token="***", extra=extra)
    adapter._load_ephemeral_config()
    return adapter


def test_missing_config_leaves_feature_disabled():
    adapter = _adapter({})

    assert adapter._ephemeral_enabled is False
    assert adapter._ephemeral_commands == frozenset({"private"})
    assert adapter._ephemeral_placeholder
    assert adapter._ephemeral_stream_updates is True


def test_present_but_not_enabled_stays_disabled():
    adapter = _adapter({"ephemeral": {"commands": ["private"]}})

    assert adapter._ephemeral_enabled is False


def test_enabled_activates_only_configured_commands():
    adapter = _adapter({"ephemeral": {"enabled": True, "commands": ["ask", "whisper"]}})

    assert adapter._ephemeral_enabled is True
    assert adapter._ephemeral_commands == frozenset({"ask", "whisper"})


def test_command_names_are_normalized():
    adapter = _adapter(
        {"ephemeral": {"enabled": True, "commands": ["/Private", "  ASK  ", "/x"]}}
    )

    assert adapter._ephemeral_commands == frozenset({"private", "ask", "x"})


def test_commands_accept_a_comma_separated_string():
    """Matches the CSV-or-list idiom the other Telegram extras already accept."""
    adapter = _adapter({"ephemeral": {"enabled": True, "commands": "/private, ask"}})

    assert adapter._ephemeral_commands == frozenset({"private", "ask"})


def test_enabled_accepts_string_booleans():
    assert _adapter({"ephemeral": {"enabled": "yes"}})._ephemeral_enabled is True
    assert _adapter({"ephemeral": {"enabled": "off"}})._ephemeral_enabled is False


def test_stream_updates_can_be_disabled():
    adapter = _adapter({"ephemeral": {"enabled": True, "stream_updates": False}})

    assert adapter._ephemeral_stream_updates is False


def test_custom_placeholder_is_used():
    adapter = _adapter({"ephemeral": {"enabled": True, "placeholder": "думаю…"}})

    assert adapter._ephemeral_placeholder == "думаю…"


def test_oversized_placeholder_is_capped_to_the_telegram_limit():
    adapter = _adapter({"ephemeral": {"enabled": True, "placeholder": "x" * 9000}})

    assert len(adapter._ephemeral_placeholder) <= TelegramAdapter.MAX_MESSAGE_LENGTH


def test_blank_placeholder_falls_back_to_the_default():
    default = _adapter({})._ephemeral_placeholder
    adapter = _adapter({"ephemeral": {"enabled": True, "placeholder": "   "}})

    assert adapter._ephemeral_placeholder == default


@pytest.mark.parametrize("bad", ["nope", 42, ["private"]])
def test_non_mapping_config_disables_and_warns(bad, caplog):
    with caplog.at_level(logging.WARNING):
        adapter = _adapter({"ephemeral": bad})

    assert adapter._ephemeral_enabled is False
    assert adapter._ephemeral_commands == frozenset({"private"})
    assert any("ephemeral" in r.message.lower() for r in caplog.records)


def test_invalid_command_entries_are_skipped_with_a_warning(caplog):
    with caplog.at_level(logging.WARNING):
        adapter = _adapter(
            {"ephemeral": {"enabled": True, "commands": ["private", 7, None, "  "]}}
        )

    assert adapter._ephemeral_commands == frozenset({"private"})
    assert any("ephemeral" in r.message.lower() for r in caplog.records)


def test_empty_command_list_disables_the_feature(caplog):
    """An enabled feature with nothing to trigger it is a misconfiguration.

    Fail closed rather than leaving the adapter advertising private mode it can
    never actually enter.
    """
    with caplog.at_level(logging.WARNING):
        adapter = _adapter({"ephemeral": {"enabled": True, "commands": []}})

    assert adapter._ephemeral_enabled is False
    assert any("ephemeral" in r.message.lower() for r in caplog.records)


def test_bad_commands_type_keeps_the_default_and_warns(caplog):
    with caplog.at_level(logging.WARNING):
        adapter = _adapter({"ephemeral": {"enabled": True, "commands": {"a": 1}}})

    assert adapter._ephemeral_enabled is True
    assert adapter._ephemeral_commands == frozenset({"private"})
    assert any("ephemeral" in r.message.lower() for r in caplog.records)


def test_is_ephemeral_command_matches_normalized_names():
    adapter = _adapter({"ephemeral": {"enabled": True, "commands": ["private"]}})

    assert adapter._is_ephemeral_command("private") is True
    assert adapter._is_ephemeral_command("/Private") is True
    assert adapter._is_ephemeral_command("status") is False


def test_is_ephemeral_command_is_false_while_disabled():
    adapter = _adapter({"ephemeral": {"commands": ["private"]}})

    assert adapter._is_ephemeral_command("private") is False
