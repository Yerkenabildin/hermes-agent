"""Command-menu registration for Telegram private (ephemeral) commands.

Bot API 10.2 lets a bot mark a command with ``is_ephemeral`` so the *user's*
invocation is invisible to everyone else in the group. That flag is only
meaningful in groups and supergroups, and only when Hermes is actually prepared
to answer privately — advertising a private-looking command Hermes would answer
publicly is the exact failure this module guards against.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from gateway.config import Platform, PlatformConfig
from tests.gateway._plugin_adapter_loader import load_plugin_adapter
from tests.gateway._real_telegram import real_telegram, real_telegram_installed

TelegramAdapter = load_plugin_adapter("telegram").TelegramAdapter

MENU = [("new", "Start a new session"), ("private", "Private prompt"), ("status", "Status")]

pytestmark = pytest.mark.skipif(
    not real_telegram_installed(),
    reason="asserts on real BotCommand serialization, not conftest's MagicMock",
)


@pytest.fixture(autouse=True)
def _use_real_sdk():
    """BotCommand.to_dict() only tells the truth on the real SDK."""
    with real_telegram():
        yield


def _adapter(extra=None):
    adapter = object.__new__(TelegramAdapter)
    adapter.platform = Platform.TELEGRAM
    adapter.config = PlatformConfig(enabled=True, token="***", extra=extra or {})
    adapter._bot = MagicMock()
    adapter._bot.set_my_commands = AsyncMock()
    adapter._forum_command_registered = set()
    adapter._forum_lock = asyncio.Lock()
    adapter._load_ephemeral_config()
    return adapter


def _enabled_adapter():
    return _adapter({"ephemeral": {"enabled": True, "commands": ["private"]}})


def _by_name(commands):
    return {c.to_dict()["command"]: c.to_dict() for c in commands}


# ---------------------------------------------------------------------------
# The command definition itself
# ---------------------------------------------------------------------------

def test_private_is_a_gateway_only_registry_command():
    from hermes_cli.commands import resolve_command, COMMAND_REGISTRY

    assert resolve_command("/private").name == "private"
    cmd = next(c for c in COMMAND_REGISTRY if c.name == "private")
    assert cmd.gateway_only is True
    assert cmd.args_hint.startswith("<")


def test_private_is_recognized_by_the_gateway_dispatcher():
    """Unrecognized commands get an "unknown command" reply — this must not."""
    from hermes_cli.commands import is_gateway_known_command

    assert is_gateway_known_command("private") is True


@pytest.mark.asyncio
async def test_unclaimed_private_command_refuses_without_echoing_the_prompt():
    """A /private that reaches slash dispatch was never private.

    The private path claims the turn earlier; getting here means the text was
    already delivered in the clear. Refuse it — and above all don't quote the
    argument back into the chat, which would republish the secret.
    """
    from gateway.slash_commands import GatewaySlashCommandsMixin

    runner = object.__new__(GatewaySlashCommandsMixin)
    event = SimpleNamespace(
        text="/private my api key is hunter2",
        get_command_args=lambda: "my api key is hunter2",
    )

    reply = await GatewaySlashCommandsMixin._handle_private_command(runner, event)

    assert "hunter2" not in reply
    assert "api key" not in reply.lower()
    assert reply.strip()


# ---------------------------------------------------------------------------
# Scope-dependent serialization
# ---------------------------------------------------------------------------

def test_group_scope_marks_the_command_ephemeral():
    adapter = _enabled_adapter()

    commands = _by_name(adapter._build_bot_commands(MENU, group_scope=True))

    assert commands["private"]["is_ephemeral"] is True
    assert "is_ephemeral" not in commands["new"]
    assert "is_ephemeral" not in commands["status"]


def test_dm_scope_omits_the_private_command_entirely():
    """In a DM every reply is already private — the command is noise there.

    More importantly, a DM-scoped /private carries no is_ephemeral flag, so
    listing it would advertise privacy the DM path never negotiated.
    """
    adapter = _enabled_adapter()

    commands = _by_name(adapter._build_bot_commands(MENU, group_scope=False))

    assert "private" not in commands
    assert set(commands) == {"new", "status"}


def test_disabled_feature_omits_the_command_from_groups():
    """Never register a falsely private command."""
    adapter = _adapter({})

    commands = _by_name(adapter._build_bot_commands(MENU, group_scope=True))

    assert "private" not in commands
    assert set(commands) == {"new", "status"}


def test_only_configured_commands_are_marked():
    adapter = _adapter({"ephemeral": {"enabled": True, "commands": ["status"]}})

    commands = _by_name(adapter._build_bot_commands(MENU, group_scope=True))

    assert commands["status"]["is_ephemeral"] is True
    assert "private" not in commands  # not configured → not advertised
    assert "is_ephemeral" not in commands["new"]


# ---------------------------------------------------------------------------
# Forum lazy registration follows the same policy
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_forum_registration_marks_the_command_ephemeral():
    adapter = _enabled_adapter()
    msg = SimpleNamespace(chat=SimpleNamespace(id=-100123, is_forum=True))

    await adapter._ensure_forum_commands(msg)

    sent = adapter._bot.set_my_commands.call_args[0][0]
    names = _by_name(sent)
    assert "private" in names
    assert names["private"]["is_ephemeral"] is True


@pytest.mark.asyncio
async def test_forum_registration_omits_the_command_when_disabled():
    adapter = _adapter({})
    msg = SimpleNamespace(chat=SimpleNamespace(id=-100123, is_forum=True))

    await adapter._ensure_forum_commands(msg)

    sent = adapter._bot.set_my_commands.call_args[0][0]
    assert "private" not in _by_name(sent)


# ---------------------------------------------------------------------------
# Capability rejection
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_rejected_flag_retries_without_the_private_command():
    """If Telegram rejects is_ephemeral, drop the command — never publish it.

    The retry keeps the rest of the menu working; falling back to an ordinary
    public /private would turn the next `/private <secret>` into a public
    message.
    """
    adapter = _enabled_adapter()
    calls = []

    async def _set(commands, scope=None):
        calls.append([c.to_dict() for c in commands])
        if len(calls) == 1:
            raise ValueError("Bad Request: unknown field is_ephemeral")

    adapter._bot.set_my_commands = AsyncMock(side_effect=_set)
    msg = SimpleNamespace(chat=SimpleNamespace(id=-100123, is_forum=True))

    await adapter._ensure_forum_commands(msg)

    assert len(calls) == 2
    assert any(c["command"] == "private" for c in calls[0])
    retried = {c["command"] for c in calls[1]}
    assert "private" not in retried
    assert {"new", "status"} <= retried
