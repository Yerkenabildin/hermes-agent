"""Pin the python-telegram-bot escape hatches Bot API 10.2 support rides on.

python-telegram-bot 22.6 targets Bot API 9.3 — it has no typed support for the
10.2 ephemeral-message surface (``Message.ephemeral_message_id``,
``Message.receiver_user``, ``ReplyParameters.ephemeral_message_id``,
``BotCommand.is_ephemeral``, ``editEphemeralMessageText``, ...).  Hermes reaches
past the SDK the same way it already does for Bot API 10.1 rich messages:
unknown *inbound* fields are read out of ``TelegramObject.api_kwargs``, and
unknown *outbound* fields are pushed through ``api_kwargs=`` / raw
``Bot.do_api_request``.

None of that is a documented stability guarantee, so these tests exist to fail
loudly if a PTB upgrade changes the behaviour the adapter depends on — either
because the escape hatch went away, or because PTB grew real typed support and
the adapter's ``api_kwargs`` fallbacks should be revisited.

There is deliberately no production code behind this module.
"""

import inspect
import sys
from importlib.machinery import PathFinder

import pytest

# tests/gateway/conftest.py installs a MagicMock ``telegram`` package for suites
# that only need the adapter's import surface. These tests assert on the real
# SDK's behaviour, so probe the filesystem (PathFinder ignores sys.modules) and
# evict the stand-in before importing. When PTB genuinely isn't installed, the
# stand-in is left untouched and the module skips.
_real_spec = PathFinder.find_spec("telegram")
if _real_spec is None or _real_spec.origin is None:  # pragma: no cover
    pytest.skip("python-telegram-bot is not installed", allow_module_level=True)

for _name in [n for n in list(sys.modules) if n == "telegram" or n.startswith("telegram.")]:
    if not hasattr(sys.modules[_name], "__file__"):
        del sys.modules[_name]

from telegram import Bot, BotCommand, Message  # noqa: E402


def _ephemeral_message_payload() -> dict:
    """A group message carrying the Bot API 10.2 ephemeral-command fields.

    ``message_id`` is 0 on purpose: the Bot API documents it as "Unique message
    identifier inside this chat; 0 for ephemeral messages", which is why the
    adapter must key ephemeral turns off ``ephemeral_message_id`` instead.
    """
    return {
        "message_id": 0,
        "date": 1_753_600_000,
        "chat": {"id": -1001234567890, "type": "supergroup"},
        "from": {"id": 32500253, "is_bot": False, "first_name": "Alice"},
        "text": "/private what is my balance",
        "ephemeral_message_id": 777,
        "receiver_user": {"id": 32500253, "is_bot": False, "first_name": "Alice"},
    }


def test_unknown_inbound_fields_survive_in_api_kwargs():
    """Inbound 10.2 fields PTB does not model must be readable, not dropped."""
    message = Message.de_json(_ephemeral_message_payload(), None)

    assert message.api_kwargs["ephemeral_message_id"] == 777
    assert message.api_kwargs["receiver_user"]["id"] == 32500253
    # Nothing typed shadows them — the adapter's "typed attribute first,
    # api_kwargs second" helper needs the typed lookup to miss here.
    assert not hasattr(message, "ephemeral_message_id")
    assert not hasattr(message, "receiver_user")


def test_unknown_inbound_fields_round_trip_through_to_dict():
    message = Message.de_json(_ephemeral_message_payload(), None)

    as_dict = message.to_dict()
    assert as_dict["ephemeral_message_id"] == 777
    assert as_dict["receiver_user"]["id"] == 32500253


def test_ephemeral_message_id_is_not_confused_with_message_id():
    """message_id is 0 for ephemeral messages — it identifies nothing."""
    message = Message.de_json(_ephemeral_message_payload(), None)

    assert message.message_id == 0
    assert message.api_kwargs["ephemeral_message_id"] != message.message_id


def test_bot_command_serializes_is_ephemeral_from_api_kwargs():
    """setMyCommands must be able to mark a command ephemeral in group scopes."""
    command = BotCommand(
        "private",
        "Send a private agent prompt inside a Telegram group",
        api_kwargs={"is_ephemeral": True},
    )

    assert command.to_dict()["is_ephemeral"] is True


def test_plain_bot_command_has_no_is_ephemeral():
    """DM/default scopes must not advertise a falsely private command."""
    assert "is_ephemeral" not in BotCommand("status", "Show status").to_dict()


def test_send_message_accepts_api_kwargs():
    """Outbound unknown params (receiver_user_id, callback_query_id) need a door."""
    assert "api_kwargs" in inspect.signature(Bot.send_message).parameters


def test_do_api_request_supports_raw_endpoints():
    """editEphemeralMessageText / deleteEphemeralMessage have no PTB binding."""
    assert inspect.iscoroutinefunction(Bot.do_api_request)

    params = inspect.signature(Bot.do_api_request).parameters
    assert "endpoint" in params
    assert "api_kwargs" in params
    # The adapter deliberately omits return_type so PTB never tries to
    # deserialize a response shape it does not model yet.
    assert params["return_type"].default is None


def test_sdk_still_lags_the_ephemeral_surface():
    """Canary: when PTB models 10.2, revisit the api_kwargs fallbacks above."""
    from telegram import ReplyParameters

    assert "ephemeral_message_id" not in ReplyParameters.__slots__
    assert "is_ephemeral" not in BotCommand.__slots__
