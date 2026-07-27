"""Lifecycle branches that bypass the streaming path must stay private too.

The stream consumer is only one way text reaches a chat. A busy session
acknowledges immediately, a draining gateway refuses, an agent exception
apologises, non-streaming mode delivers one final message, and slash handlers
return strings. All of those go out through the adapter's ordinary send —
which, for a private turn, is a message in the group.

Each of them is reached *after* the 15-second initiation window has closed, so
"send it privately instead" is not available either. The only correct target is
the placeholder claimed at the start of the turn.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from gateway.config import Platform, PlatformConfig
from gateway.platforms.base import MessageEvent, MessageType
from gateway.session import SessionSource
from tests.gateway._plugin_adapter_loader import load_plugin_adapter

TelegramAdapter = load_plugin_adapter("telegram").TelegramAdapter

CHAT_ID = "-1001234567890"
RECEIVER = 32500253
PLACEHOLDER_ID = 9001


def _event():
    source = SessionSource(
        platform=Platform.TELEGRAM,
        chat_id=CHAT_ID,
        chat_type="group",
        user_id=str(RECEIVER),
        thread_id="42",
        response_visibility="sender",
    )
    event = MessageEvent(
        text="what is my balance",
        message_type=MessageType.COMMAND,
        source=source,
        message_id=None,
    )
    event.response_metadata = {
        "visibility": "sender",
        "telegram_ephemeral": True,
        "telegram_receiver_user_id": RECEIVER,
        "telegram_ephemeral_message_id": str(PLACEHOLDER_ID),
    }
    return event


def _adapter():
    adapter = object.__new__(TelegramAdapter)
    adapter.platform = Platform.TELEGRAM
    adapter.config = PlatformConfig(
        enabled=True, token="***",
        extra={"ephemeral": {"enabled": True, "commands": ["private"]}},
    )
    adapter._load_ephemeral_config()
    adapter._reply_to_mode = "first"
    adapter._disable_link_previews = False
    adapter._bot = MagicMock()
    adapter._bot.do_api_request = AsyncMock(return_value=True)
    adapter._bot.send_message = AsyncMock()
    adapter._bot.edit_message_text = AsyncMock()
    return adapter


# ---------------------------------------------------------------------------
# A late "send" is really an edit
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_late_send_writes_into_the_placeholder():
    """Busy acks, errors and non-streaming finals all arrive after the window.

    They call send(), but a private turn owns exactly one message, and the
    anchor that could open a second one has long expired.
    """
    adapter = _adapter()
    metadata = {
        "telegram_ephemeral": True,
        "telegram_receiver_user_id": RECEIVER,
        "telegram_ephemeral_message_id": str(PLACEHOLDER_ID),
    }

    result = await adapter.send(CHAT_ID, "I'm still working on your last request.", metadata=metadata)

    assert result.success is True
    endpoint, = adapter._bot.do_api_request.call_args.args
    assert endpoint == "editEphemeralMessageText"
    payload = adapter._bot.do_api_request.call_args.kwargs["api_kwargs"]
    assert payload["ephemeral_message_id"] == PLACEHOLDER_ID
    adapter._bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_late_send_without_a_placeholder_still_refuses_publicly():
    adapter = _adapter()
    metadata = {"telegram_ephemeral": True, "telegram_receiver_user_id": RECEIVER}

    result = await adapter.send(CHAT_ID, "something went wrong", metadata=metadata)

    assert result.success is False
    adapter._bot.send_message.assert_not_called()
    adapter._bot.do_api_request.assert_not_called()


@pytest.mark.asyncio
async def test_a_fresh_turn_still_opens_a_new_private_message():
    """The initiation path must not be swallowed by the edit shortcut."""
    adapter = _adapter()
    adapter._bot.do_api_request = AsyncMock(
        return_value={"message_id": 0, "ephemeral_message_id": PLACEHOLDER_ID}
    )
    metadata = {
        "telegram_ephemeral": True,
        "telegram_receiver_user_id": RECEIVER,
        "telegram_reply_ephemeral_message_id": 777,
    }

    result = await adapter.send(CHAT_ID, "⏳ Working…", metadata=metadata)

    assert result.success is True
    endpoint, = adapter._bot.do_api_request.call_args.args
    assert endpoint == "sendMessage"


# ---------------------------------------------------------------------------
# The adapter-level reply paths carry the contract
# ---------------------------------------------------------------------------

def test_response_metadata_reaches_every_adapter_reply_path():
    from gateway.platforms.base import _response_metadata_for_event

    metadata = _response_metadata_for_event(_event())

    assert metadata["telegram_ephemeral"] is True
    assert metadata["telegram_receiver_user_id"] == RECEIVER
    assert metadata["telegram_ephemeral_message_id"] == str(PLACEHOLDER_ID)


def test_ordinary_events_keep_their_thread_metadata_unchanged():
    from gateway.platforms.base import (
        _response_metadata_for_event,
        _thread_metadata_for_source,
        _reply_anchor_for_event,
    )

    source = SessionSource(
        platform=Platform.TELEGRAM, chat_id=CHAT_ID, chat_type="group", thread_id="42",
    )
    event = MessageEvent(text="hello", source=source, message_id="4242")

    assert _response_metadata_for_event(event) == _thread_metadata_for_source(
        source, _reply_anchor_for_event(event),
    )


def test_private_event_has_no_reply_anchor():
    """message_id is 0 on an ephemeral message; it must never become an anchor."""
    from gateway.platforms.base import _reply_anchor_for_event

    assert _reply_anchor_for_event(_event()) is None


# ---------------------------------------------------------------------------
# Nothing persists a delivery slot
# ---------------------------------------------------------------------------

def test_delivery_ids_are_not_persisted_with_the_session():
    """Ephemeral ids are reused after a message expires.

    A stale one restored from disk would address a different message — quite
    possibly a different user's.
    """
    event = _event()

    persisted = event.source.to_dict()

    assert persisted["response_visibility"] == "sender"
    assert not any("ephemeral" in key for key in persisted)
    assert not any("receiver" in key for key in persisted)


@pytest.mark.asyncio
async def test_typing_indicator_is_suppressed_on_private_turns():
    """sendChatAction has no receiver_user_id — "typing…" is chat-wide.

    Showing it would announce to the whole group that someone is having a
    private exchange, and clutter the conversation this feature exists to keep
    clean.
    """
    adapter = _adapter()
    adapter._bot.send_chat_action = AsyncMock()

    await adapter.send_typing(CHAT_ID, metadata={"telegram_ephemeral": True})

    adapter._bot.send_chat_action.assert_not_called()


@pytest.mark.asyncio
async def test_typing_indicator_still_works_for_ordinary_turns():
    adapter = _adapter()
    adapter._bot.send_chat_action = AsyncMock()

    await adapter.send_typing(CHAT_ID, metadata={"thread_id": "42"})

    adapter._bot.send_chat_action.assert_awaited()


def test_agent_run_takes_the_delivery_contract_as_an_argument():
    """The agent-run layer never sees the event, so the ids must be passed.

    Reading them off an event downstream is not an option — _run_agent_inner
    and the proxy runner take a source, not an event — and a stream that loses
    them falls back to an ordinary message in the chat.
    """
    import inspect
    from gateway.run import GatewayRunner

    for name in ("_run_agent", "_run_agent_inner", "_run_agent_via_proxy"):
        params = inspect.signature(getattr(GatewayRunner, name)).parameters
        assert "response_metadata" in params, name
