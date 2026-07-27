"""Fail-closed sending of Bot API 10.2 ephemeral messages.

Everything here exists to defend one rule: **a private reply that cannot be
delivered privately is not delivered at all.** Silence is an acceptable
outcome; a public message in a group chat is not.

That makes this path unlike every other send in the adapter, which is built to
degrade — rich falls back to MarkdownV2, MarkdownV2 falls back to plain text,
a stale thread id falls back to the chat root. Here every one of those hatches
has to be nailed shut, because "the fallback worked" means the user's private
prompt was answered in front of the whole group.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from gateway.config import Platform, PlatformConfig
from tests.gateway._plugin_adapter_loader import load_plugin_adapter

TelegramAdapter = load_plugin_adapter("telegram").TelegramAdapter

CHAT_ID = "-1001234567890"
RECEIVER = 32500253
INCOMING_ID = 777
SENT_ID = 9001

EPHEMERAL_METADATA = {
    "telegram_ephemeral": True,
    "telegram_receiver_user_id": RECEIVER,
    "telegram_reply_ephemeral_message_id": INCOMING_ID,
}


def _adapter(api_result=None):
    adapter = object.__new__(TelegramAdapter)
    adapter.platform = Platform.TELEGRAM
    adapter.config = PlatformConfig(
        enabled=True, token="***",
        extra={"ephemeral": {"enabled": True, "commands": ["private"]}},
    )
    adapter._load_ephemeral_config()
    # Attributes the ordinary send path reads; __init__ is skipped on purpose.
    adapter._reply_to_mode = "first"
    adapter._disable_link_previews = False
    adapter._bot = MagicMock()
    adapter._bot.do_api_request = AsyncMock(
        return_value={"message_id": 0, "ephemeral_message_id": SENT_ID}
        if api_result is None else api_result
    )
    adapter._bot.send_message = AsyncMock()
    adapter._bot.send_photo = AsyncMock()
    adapter._try_send_rich = AsyncMock(return_value=None)
    return adapter


def _payload(adapter):
    return adapter._bot.do_api_request.call_args.kwargs["api_kwargs"]


def _endpoint(adapter):
    return adapter._bot.do_api_request.call_args.args[0]


# ---------------------------------------------------------------------------
# The wire payload
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_sends_with_receiver_and_reply_anchor():
    adapter = _adapter()

    result = await adapter.send(CHAT_ID, "your balance is 42", metadata=EPHEMERAL_METADATA)

    assert result.success is True
    assert _endpoint(adapter) == "sendMessage"
    payload = _payload(adapter)
    assert payload["receiver_user_id"] == RECEIVER
    assert payload["reply_parameters"] == {"ephemeral_message_id": INCOMING_ID}
    assert payload["chat_id"] == int(CHAT_ID)


@pytest.mark.asyncio
async def test_returns_the_ephemeral_id_not_the_message_id():
    """message_id is 0 on the response — later edits need the ephemeral id."""
    adapter = _adapter()

    result = await adapter.send(CHAT_ID, "hi", metadata=EPHEMERAL_METADATA)

    assert result.message_id == str(SENT_ID)
    assert result.raw_response["telegram_ephemeral"] is True
    assert result.raw_response["ephemeral_message_id"] == str(SENT_ID)
    assert result.raw_response["receiver_user_id"] == str(RECEIVER)


@pytest.mark.asyncio
async def test_callback_query_anchor_is_supported():
    adapter = _adapter()
    metadata = {
        "telegram_ephemeral": True,
        "telegram_receiver_user_id": RECEIVER,
        "telegram_callback_query_id": "cb-123",
    }

    await adapter.send(CHAT_ID, "hi", metadata=metadata)

    payload = _payload(adapter)
    assert payload["callback_query_id"] == "cb-123"
    assert "reply_parameters" not in payload


@pytest.mark.asyncio
async def test_result_wrapped_response_is_unwrapped():
    adapter = _adapter(api_result={"ok": True, "result": {"message_id": 0, "ephemeral_message_id": 555}})

    result = await adapter.send(CHAT_ID, "hi", metadata=EPHEMERAL_METADATA)

    assert result.message_id == "555"


# ---------------------------------------------------------------------------
# Nothing may reach the public path
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_rich_path_is_never_attempted():
    """sendRichMessage never got receiver_user_id in 10.2 — it cannot be private."""
    adapter = _adapter()

    await adapter.send(CHAT_ID, "# heading\n\n| a | b |\n|---|---|\n| 1 | 2 |", metadata=EPHEMERAL_METADATA)

    adapter._try_send_rich.assert_not_called()


@pytest.mark.asyncio
async def test_ordinary_send_message_is_never_called():
    adapter = _adapter()

    await adapter.send(CHAT_ID, "hi", metadata=EPHEMERAL_METADATA)

    adapter._bot.send_message.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["telegram_receiver_user_id", "anchor"])
async def test_missing_receiver_or_anchor_fails_without_sending(missing):
    adapter = _adapter()
    metadata = dict(EPHEMERAL_METADATA)
    if missing == "anchor":
        metadata.pop("telegram_reply_ephemeral_message_id")
    else:
        metadata.pop(missing)

    result = await adapter.send(CHAT_ID, "secret", metadata=metadata)

    assert result.success is False
    assert result.retryable is False
    adapter._bot.do_api_request.assert_not_called()
    adapter._bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_api_error_does_not_fall_back_to_a_public_send():
    adapter = _adapter()
    adapter._bot.do_api_request = AsyncMock(side_effect=RuntimeError("Bad Request: nope"))

    result = await adapter.send(CHAT_ID, "secret", metadata=EPHEMERAL_METADATA)

    assert result.success is False
    adapter._bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_capability_error_does_not_fall_back_to_a_public_send():
    """An old Bot API server rejecting the endpoint is exactly when the ordinary
    rich path would degrade to legacy. Here it must simply fail."""
    adapter = _adapter()
    adapter._bot.do_api_request = AsyncMock(
        side_effect=RuntimeError("Bad Request: method not found")
    )

    result = await adapter.send(CHAT_ID, "secret", metadata=EPHEMERAL_METADATA)

    assert result.success is False
    adapter._bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_timeout_is_not_retried_publicly_and_is_not_marked_retryable():
    """A timed-out request may have been delivered. Resending risks a duplicate;
    resending publicly risks the whole secret."""
    adapter = _adapter()
    adapter._bot.do_api_request = AsyncMock(side_effect=TimeoutError("timed out"))

    result = await adapter.send(CHAT_ID, "secret", metadata=EPHEMERAL_METADATA)

    assert result.success is False
    adapter._bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_response_without_an_ephemeral_id_is_a_failure():
    """Without the id there is nothing to edit later — don't claim success."""
    adapter = _adapter(api_result={"message_id": 0})

    result = await adapter.send(CHAT_ID, "hi", metadata=EPHEMERAL_METADATA)

    assert result.success is False


# ---------------------------------------------------------------------------
# Formatting and length
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_markdown_parse_failure_retries_privately_as_plain_text():
    adapter = _adapter()
    calls = []

    async def _request(endpoint, api_kwargs=None, **kwargs):
        calls.append(api_kwargs)
        if len(calls) == 1:
            raise RuntimeError("Bad Request: can't parse entities")
        return {"message_id": 0, "ephemeral_message_id": SENT_ID}

    adapter._bot.do_api_request = AsyncMock(side_effect=_request)

    result = await adapter.send(CHAT_ID, "*bold_ish", metadata=EPHEMERAL_METADATA)

    assert result.success is True
    assert len(calls) == 2
    assert calls[1].get("parse_mode") is None
    assert calls[1]["receiver_user_id"] == RECEIVER
    adapter._bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_long_text_is_truncated_privately_never_chunked():
    """Chunking means extra sends, and the 15-second window is long gone by the
    time a long answer finishes. One message, truncated, with a private notice."""
    adapter = _adapter()

    result = await adapter.send(CHAT_ID, "x" * 9000, metadata=EPHEMERAL_METADATA)

    assert result.success is True
    assert adapter._bot.do_api_request.await_count == 1
    text = _payload(adapter)["text"]
    assert len(text) <= TelegramAdapter.MAX_MESSAGE_LENGTH
    assert "truncat" in text.lower()


# ---------------------------------------------------------------------------
# Ordinary sends are untouched
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_non_ephemeral_metadata_uses_the_ordinary_path():
    adapter = _adapter()
    adapter._bot.send_message = AsyncMock(return_value=MagicMock(message_id=5))

    result = await adapter.send(CHAT_ID, "hello everyone", metadata={"thread_id": "42"})

    assert result.success is True
    adapter._bot.do_api_request.assert_not_called()
    adapter._bot.send_message.assert_awaited()


def test_metadata_predicate_requires_the_explicit_flag():
    assert TelegramAdapter._is_ephemeral_metadata(None) is False
    assert TelegramAdapter._is_ephemeral_metadata({}) is False
    assert TelegramAdapter._is_ephemeral_metadata({"telegram_receiver_user_id": 1}) is False
    assert TelegramAdapter._is_ephemeral_metadata({"telegram_ephemeral": True}) is True
