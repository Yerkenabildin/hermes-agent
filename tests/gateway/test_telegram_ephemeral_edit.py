"""Editing and deleting Bot API 10.2 ephemeral messages.

Editing is what makes the feature usable at all. A non-admin bot can only
*initiate* a private message within 15 seconds of the user's command, but
``editEphemeralMessageText`` carries no such window — so Hermes claims a
placeholder immediately and then edits it for as long as the agent runs.

Ephemeral messages are addressed by ``(chat_id, receiver_user_id,
ephemeral_message_id)``. The ordinary ``editMessageText``/``deleteMessage``
endpoints cannot reach them, and none of the ordinary recovery paths — rich
finalize, overflow split, a fresh public send — may be allowed to run.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from gateway.config import Platform, PlatformConfig
from tests.gateway._plugin_adapter_loader import load_plugin_adapter

TelegramAdapter = load_plugin_adapter("telegram").TelegramAdapter

CHAT_ID = "-1001234567890"
RECEIVER = 32500253
EPHEMERAL_ID = 9001

METADATA = {
    "telegram_ephemeral": True,
    "telegram_receiver_user_id": RECEIVER,
    "telegram_ephemeral_message_id": EPHEMERAL_ID,
}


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
    adapter._rich_messages_enabled = True
    adapter._rich_send_disabled = False
    adapter._bot = MagicMock()
    adapter._bot.do_api_request = AsyncMock(return_value=True)
    adapter._bot.edit_message_text = AsyncMock()
    adapter._bot.delete_message = AsyncMock()
    adapter._bot.send_message = AsyncMock()
    adapter._try_edit_rich = AsyncMock(return_value=None)
    adapter._edit_overflow_split = AsyncMock()
    return adapter


def _call(adapter):
    return adapter._bot.do_api_request.call_args


# ---------------------------------------------------------------------------
# Edit
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_edit_uses_the_dedicated_endpoint_and_identity_tuple():
    adapter = _adapter()

    result = await adapter.edit_message(CHAT_ID, str(EPHEMERAL_ID), "balance: 42", metadata=METADATA)

    assert result.success is True
    endpoint, = _call(adapter).args
    payload = _call(adapter).kwargs["api_kwargs"]
    assert endpoint == "editEphemeralMessageText"
    assert payload["chat_id"] == int(CHAT_ID)
    assert payload["receiver_user_id"] == RECEIVER
    assert payload["ephemeral_message_id"] == EPHEMERAL_ID
    assert payload["text"] == "balance: 42"
    adapter._bot.edit_message_text.assert_not_called()


@pytest.mark.asyncio
async def test_edit_keeps_the_ephemeral_id_as_the_message_id():
    """The consumer edits the same placeholder over and over."""
    adapter = _adapter()

    result = await adapter.edit_message(CHAT_ID, str(EPHEMERAL_ID), "hi", metadata=METADATA)

    assert result.message_id == str(EPHEMERAL_ID)


@pytest.mark.asyncio
async def test_rich_finalize_is_never_attempted():
    """editEphemeralMessageText has no rich_message parameter."""
    adapter = _adapter()

    await adapter.edit_message(
        CHAT_ID, str(EPHEMERAL_ID),
        "| a | b |\n|---|---|\n| 1 | 2 |",
        finalize=True, metadata=METADATA,
    )

    adapter._try_edit_rich.assert_not_called()


@pytest.mark.asyncio
async def test_overflow_is_truncated_privately_not_split():
    """A split would need extra public sends — and extra anchors we don't have."""
    adapter = _adapter()

    result = await adapter.edit_message(
        CHAT_ID, str(EPHEMERAL_ID), "x" * 9000, finalize=True, metadata=METADATA,
    )

    assert result.success is True
    adapter._edit_overflow_split.assert_not_called()
    text = _call(adapter).kwargs["api_kwargs"]["text"]
    assert len(text) <= TelegramAdapter.MAX_MESSAGE_LENGTH
    assert "truncat" in text.lower()


@pytest.mark.asyncio
async def test_markdown_parse_failure_retries_on_the_same_endpoint():
    adapter = _adapter()
    calls = []

    async def _request(endpoint, api_kwargs=None, **kwargs):
        calls.append((endpoint, api_kwargs))
        if len(calls) == 1:
            raise RuntimeError("Bad Request: can't parse entities")
        return True

    adapter._bot.do_api_request = AsyncMock(side_effect=_request)

    result = await adapter.edit_message(CHAT_ID, str(EPHEMERAL_ID), "*bad_", metadata=METADATA)

    assert result.success is True
    assert [endpoint for endpoint, _ in calls] == [
        "editEphemeralMessageText", "editEphemeralMessageText",
    ]
    adapter._bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_missing_receiver_fails_closed():
    adapter = _adapter()
    metadata = {"telegram_ephemeral": True, "telegram_ephemeral_message_id": EPHEMERAL_ID}

    result = await adapter.edit_message(CHAT_ID, str(EPHEMERAL_ID), "secret", metadata=metadata)

    assert result.success is False
    assert result.retryable is False
    adapter._bot.do_api_request.assert_not_called()
    adapter._bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_expired_message_is_a_permanent_failure_with_no_public_resend():
    """A user restarting their client drops the message. Nothing to recover to."""
    adapter = _adapter()
    adapter._bot.do_api_request = AsyncMock(
        side_effect=RuntimeError("Bad Request: message to edit not found")
    )

    result = await adapter.edit_message(CHAT_ID, str(EPHEMERAL_ID), "secret", metadata=METADATA)

    assert result.success is False
    assert result.retryable is False
    adapter._bot.send_message.assert_not_called()
    adapter._bot.edit_message_text.assert_not_called()


@pytest.mark.asyncio
async def test_edit_falls_back_to_the_message_id_argument():
    """The consumer passes the id positionally; metadata may not repeat it."""
    adapter = _adapter()
    metadata = {"telegram_ephemeral": True, "telegram_receiver_user_id": RECEIVER}

    await adapter.edit_message(CHAT_ID, "4242", "hi", metadata=metadata)

    assert _call(adapter).kwargs["api_kwargs"]["ephemeral_message_id"] == 4242


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_delete_uses_the_dedicated_endpoint():
    adapter = _adapter()

    ok = await adapter.delete_message(CHAT_ID, str(EPHEMERAL_ID), metadata=METADATA)

    assert ok is True
    endpoint, = _call(adapter).args
    payload = _call(adapter).kwargs["api_kwargs"]
    assert endpoint == "deleteEphemeralMessage"
    assert payload["receiver_user_id"] == RECEIVER
    assert payload["ephemeral_message_id"] == EPHEMERAL_ID
    adapter._bot.delete_message.assert_not_called()


@pytest.mark.asyncio
async def test_delete_without_a_receiver_does_not_touch_the_ordinary_endpoint():
    """Deleting the wrong message id publicly would be a visible mistake."""
    adapter = _adapter()

    ok = await adapter.delete_message(
        CHAT_ID, str(EPHEMERAL_ID), metadata={"telegram_ephemeral": True},
    )

    assert ok is False
    adapter._bot.delete_message.assert_not_called()
    adapter._bot.do_api_request.assert_not_called()


# ---------------------------------------------------------------------------
# Ordinary behaviour is unchanged
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_ordinary_edit_is_untouched():
    adapter = _adapter()
    adapter._bot.edit_message_text = AsyncMock(return_value=MagicMock(message_id=5))

    await adapter.edit_message(CHAT_ID, "5", "hello", metadata={"thread_id": "42"})

    adapter._bot.do_api_request.assert_not_called()
    adapter._bot.edit_message_text.assert_awaited()


@pytest.mark.asyncio
async def test_ordinary_delete_is_untouched_without_metadata():
    adapter = _adapter()

    ok = await adapter.delete_message(CHAT_ID, "5")

    assert ok is True
    adapter._bot.delete_message.assert_awaited()
    adapter._bot.do_api_request.assert_not_called()
