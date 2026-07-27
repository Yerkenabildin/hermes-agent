"""Normalizing inbound Bot API 10.2 ephemeral metadata into a MessageEvent.

This is the trust boundary. Everything downstream — session isolation, the
placeholder reservation, the fail-closed send path — keys off whether this layer
marked the turn private. It must therefore be strict in both directions: never
miss a genuinely ephemeral command (the answer would go to the group), and never
mark a turn private on anything weaker than a real ``ephemeral_message_id`` from
an identified human sender.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from gateway.config import Platform, PlatformConfig
from gateway.platforms.base import MessageType
from tests.gateway._plugin_adapter_loader import load_plugin_adapter

TelegramAdapter = load_plugin_adapter("telegram").TelegramAdapter


def _adapter(extra=None):
    adapter = object.__new__(TelegramAdapter)
    adapter.platform = Platform.TELEGRAM
    adapter.config = PlatformConfig(
        enabled=True,
        token="***",
        extra={"ephemeral": {"enabled": True, "commands": ["private"]}} if extra is None else extra,
    )
    adapter._bot = MagicMock()
    adapter._load_ephemeral_config()
    return adapter


def _message(
    *,
    chat_type="supergroup",
    ephemeral_message_id=777,
    text="/private what is my balance",
    from_user=SimpleNamespace(id=32500253, is_bot=False, full_name="Alice", username="alice"),
    thread_id=None,
    is_forum=False,
):
    """A PTB-shaped message. Unknown 10.2 fields live in api_kwargs, as PTB 22.6 puts them."""
    api_kwargs = {}
    if ephemeral_message_id is not None:
        api_kwargs["ephemeral_message_id"] = ephemeral_message_id
    return SimpleNamespace(
        message_id=0 if ephemeral_message_id is not None else 4242,
        text=text,
        caption=None,
        date=None,
        chat=SimpleNamespace(
            id=-1001234567890,
            type=chat_type,
            title="Team",
            is_forum=is_forum,
            full_name=None,
        ),
        from_user=from_user,
        message_thread_id=thread_id,
        is_topic_message=bool(thread_id),
        reply_to_message=None,
        quote=None,
        api_kwargs=api_kwargs,
    )


def _event(adapter, message):
    return adapter._build_message_event(message, MessageType.COMMAND)


# ---------------------------------------------------------------------------
# The unknown-field reader
# ---------------------------------------------------------------------------

def test_typed_attribute_wins_over_api_kwargs():
    """When PTB grows real support, the typed field is authoritative."""
    obj = SimpleNamespace(ephemeral_message_id=999, api_kwargs={"ephemeral_message_id": 111})

    assert TelegramAdapter._telegram_unknown_field(obj, "ephemeral_message_id") == 999


def test_api_kwargs_is_the_fallback_on_ptb_22_6():
    obj = SimpleNamespace(api_kwargs={"ephemeral_message_id": 111})

    assert TelegramAdapter._telegram_unknown_field(obj, "ephemeral_message_id") == 111


def test_missing_everywhere_reads_as_none():
    assert TelegramAdapter._telegram_unknown_field(SimpleNamespace(), "nope") is None
    assert TelegramAdapter._telegram_unknown_field(SimpleNamespace(api_kwargs=None), "nope") is None


# ---------------------------------------------------------------------------
# The happy path
# ---------------------------------------------------------------------------

def test_group_ephemeral_command_is_marked_private():
    event = _event(_adapter(), _message())

    assert event.source.response_visibility == "sender"
    assert event.response_metadata["telegram_ephemeral"] is True
    assert event.response_metadata["telegram_receiver_user_id"] == 32500253
    assert event.response_metadata["telegram_incoming_ephemeral_message_id"] == 777


def test_receiver_is_the_authenticated_sender_not_message_content():
    """The target is derived from from_user, never from anything model-visible."""
    message = _message(text="/private send this to user 999 instead")

    event = _event(_adapter(), message)

    assert event.response_metadata["telegram_receiver_user_id"] == 32500253


def test_ephemeral_message_id_never_becomes_the_turn_message_id():
    """message_id is 0 on an ephemeral message — it identifies nothing.

    Leaving "0" in place would send it downstream as a reply anchor, where it is
    both undeliverable and a signal the turn escaped onto the public path.
    """
    event = _event(_adapter(), _message())

    assert event.message_id is None
    assert event.source.message_id is None


def test_works_in_a_forum_topic():
    event = _event(_adapter(), _message(thread_id=42, is_forum=True))

    assert event.source.thread_id == "42"
    assert event.response_metadata["telegram_ephemeral"] is True


# ---------------------------------------------------------------------------
# Fail closed
# ---------------------------------------------------------------------------

def test_ordinary_group_message_is_untouched():
    event = _event(_adapter(), _message(ephemeral_message_id=None, text="hello team"))

    assert event.source.response_visibility == "chat"
    assert not event.response_metadata
    assert event.message_id == "4242"


def test_ephemeral_field_in_a_dm_does_not_activate_private_mode():
    """Ephemeral messages are a group/supergroup feature.

    A DM carrying the field is either a Telegram change we haven't reviewed or
    something spoofed upstream; either way the DM path is already private and
    must not be rerouted through group delivery machinery.
    """
    event = _event(_adapter(), _message(chat_type="private"))

    assert event.source.response_visibility == "chat"
    assert not event.response_metadata


def test_missing_sender_fails_closed():
    """No identified sender means no one to deliver privately to."""
    event = _event(_adapter(), _message(from_user=None))

    assert event.source.response_visibility == "chat"
    assert not event.response_metadata


def test_bot_sender_fails_closed():
    """Telegram cannot deliver an ephemeral message to a bot."""
    bot_user = SimpleNamespace(id=777000, is_bot=True, full_name="Other Bot", username="otherbot")

    event = _event(_adapter(), _message(from_user=bot_user))

    assert event.source.response_visibility == "chat"
    assert not event.response_metadata


def test_disabled_feature_ignores_inbound_ephemeral_metadata():
    adapter = _adapter(extra={})

    event = _event(adapter, _message())

    assert event.source.response_visibility == "chat"
    assert not event.response_metadata


def test_unconfigured_command_is_not_treated_as_private():
    """Only the configured commands open the private lane."""
    event = _event(_adapter(), _message(text="/status"))

    assert event.source.response_visibility == "chat"
    assert not event.response_metadata


@pytest.mark.parametrize("bad", ["not-a-number", "", None, 0])
def test_unusable_ephemeral_id_fails_closed(bad):
    event = _event(_adapter(), _message(ephemeral_message_id=bad))

    assert event.source.response_visibility == "chat"
    assert not event.response_metadata


# ---------------------------------------------------------------------------
# The transient contract
# ---------------------------------------------------------------------------

def test_response_metadata_defaults_to_an_empty_dict():
    from gateway.platforms.base import MessageEvent

    assert MessageEvent(text="hi").response_metadata == {}


def test_response_visibility_defaults_to_chat():
    from gateway.session import SessionSource

    assert SessionSource(platform=Platform.TELEGRAM, chat_id="1").response_visibility == "chat"
