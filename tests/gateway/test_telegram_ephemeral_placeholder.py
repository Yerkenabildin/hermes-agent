"""Claiming the private placeholder before the agent starts.

A non-admin bot may only open a private exchange **within 15 seconds** of the
user's command, using the inbound ephemeral message as an anchor. Agents
routinely take longer than that to produce a first token, so waiting for the
answer would miss the window entirely — and there is no public fallback to miss
it into.

So the gateway claims the slot first: send a placeholder immediately, keep the
returned ephemeral id, and let everything downstream edit that one message.
Editing carries no deadline, so a twenty-minute turn is fine once the
placeholder exists.
"""

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from gateway.config import Platform
from gateway.session import SessionSource
from gateway.platforms.base import MessageEvent, MessageType


class _Runner:
    """Just enough GatewayRunner to exercise the private claim."""

    def __init__(self, adapter):
        self.adapters = {Platform.TELEGRAM: adapter}


def _runner(adapter):
    from gateway.run import GatewayRunner

    runner = object.__new__(GatewayRunner)
    runner.adapters = {Platform.TELEGRAM: adapter}
    return runner


def _adapter(send_result=None):
    adapter = SimpleNamespace()
    adapter._ephemeral_placeholder = "⏳ Working…"
    adapter.send = AsyncMock(
        return_value=send_result
        if send_result is not None
        else SimpleNamespace(success=True, message_id="9001", error=None)
    )
    return adapter


def _event(text="/private what is my balance", age_seconds=0.0, ephemeral=True):
    source = SessionSource(
        platform=Platform.TELEGRAM,
        chat_id="-1001234567890",
        chat_type="group",
        user_id="32500253",
        thread_id="42",
        response_visibility="sender" if ephemeral else "chat",
    )
    event = MessageEvent(
        text=text,
        message_type=MessageType.COMMAND,
        source=source,
        message_id=None if ephemeral else "4242",
        raw_message=SimpleNamespace(date=None),
    )
    if ephemeral:
        event.response_metadata = {
            "visibility": "sender",
            "telegram_ephemeral": True,
            "telegram_receiver_user_id": 32500253,
            "telegram_incoming_ephemeral_message_id": 777,
            # Stamped by the adapter at ingest: monotonic beats message.date,
            # which has one-second granularity and depends on clock agreement.
            "telegram_ephemeral_anchor_monotonic": time.monotonic() - age_seconds,
        }
    return event


# ---------------------------------------------------------------------------
# Claiming the slot
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_placeholder_is_sent_with_the_inbound_anchor():
    adapter = _adapter()
    runner = _runner(adapter)
    event = _event()

    claimed = await runner._claim_private_placeholder(event)

    assert claimed is True
    metadata = adapter.send.call_args.kwargs["metadata"]
    assert metadata["telegram_ephemeral"] is True
    assert metadata["telegram_receiver_user_id"] == 32500253
    assert metadata["telegram_reply_ephemeral_message_id"] == 777


@pytest.mark.asyncio
async def test_returned_id_is_recorded_for_later_edits():
    adapter = _adapter()
    runner = _runner(adapter)
    event = _event()

    await runner._claim_private_placeholder(event)

    assert event.response_metadata["telegram_ephemeral_message_id"] == "9001"


@pytest.mark.asyncio
async def test_command_is_unwrapped_into_a_plain_prompt():
    """The agent should see the question, not the command that carried it."""
    adapter = _adapter()
    runner = _runner(adapter)
    event = _event(text="/private what is my balance")

    await runner._claim_private_placeholder(event)

    assert event.text == "what is my balance"


@pytest.mark.asyncio
async def test_bot_suffixed_command_is_unwrapped_too():
    adapter = _adapter()
    runner = _runner(adapter)
    event = _event(text="/private@hermes_bot check the logs")

    await runner._claim_private_placeholder(event)

    assert event.text == "check the logs"


@pytest.mark.asyncio
async def test_empty_prompt_returns_private_usage_without_starting_a_turn():
    adapter = _adapter()
    runner = _runner(adapter)
    event = _event(text="/private")

    claimed = await runner._claim_private_placeholder(event)

    assert claimed is False
    assert event.response_metadata.get("telegram_private_refused") is True
    # Usage text still went out privately, not into the group.
    assert adapter.send.await_count == 1
    assert adapter.send.call_args.kwargs["metadata"]["telegram_ephemeral"] is True


# ---------------------------------------------------------------------------
# Fail closed
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_failed_placeholder_stops_the_turn():
    """No private slot means no way to answer. Don't run the agent."""
    adapter = _adapter(SimpleNamespace(success=False, message_id=None, error="nope"))
    runner = _runner(adapter)
    event = _event()

    claimed = await runner._claim_private_placeholder(event)

    assert claimed is False
    assert event.response_metadata.get("telegram_private_refused") is True


@pytest.mark.asyncio
async def test_expired_window_is_not_even_attempted():
    """Past ~15 seconds Telegram will not accept the anchor.

    Sending anyway is the dangerous option: without a usable anchor the API
    delivers an ordinary public message. Stay silent instead.
    """
    adapter = _adapter()
    runner = _runner(adapter)
    event = _event(age_seconds=30)

    claimed = await runner._claim_private_placeholder(event)

    assert claimed is False
    adapter.send.assert_not_called()


@pytest.mark.asyncio
async def test_window_check_leaves_headroom_for_the_send_itself():
    """A claim started at 14.5s would lose the race against its own round-trip."""
    adapter = _adapter()
    runner = _runner(adapter)
    event = _event(age_seconds=14.0)

    claimed = await runner._claim_private_placeholder(event)

    assert claimed is False
    adapter.send.assert_not_called()


@pytest.mark.asyncio
async def test_comfortable_window_still_claims():
    adapter = _adapter()
    runner = _runner(adapter)
    event = _event(age_seconds=2.0)

    assert await runner._claim_private_placeholder(event) is True


@pytest.mark.asyncio
async def test_non_private_events_are_left_alone():
    adapter = _adapter()
    runner = _runner(adapter)
    event = _event(text="/private secret", ephemeral=False)

    claimed = await runner._claim_private_placeholder(event)

    assert claimed is False
    adapter.send.assert_not_called()
    assert event.text == "/private secret"  # refusal path handles it later


# ---------------------------------------------------------------------------
# Seeding the stream consumer
# ---------------------------------------------------------------------------

def test_consumer_seeded_with_the_placeholder_edits_instead_of_sending():
    from gateway.stream_consumer import GatewayStreamConsumer
    from unittest.mock import MagicMock

    adapter = MagicMock()
    adapter.REQUIRES_EDIT_FINALIZE = False
    adapter.MAX_MESSAGE_LENGTH = 4096
    adapter.send = AsyncMock()
    adapter.edit_message = AsyncMock(
        return_value=SimpleNamespace(success=True, message_id="9001")
    )

    consumer = GatewayStreamConsumer(
        adapter,
        chat_id="-1001234567890",
        initial_message_id="9001",
        initial_message_text="⏳ Working…",
    )

    assert consumer._message_id == "9001"
    assert consumer._already_sent is True
    assert consumer._message_created_ts is not None


def test_seeded_placeholder_text_does_not_count_as_delivered_content():
    """The placeholder is furniture, not an answer.

    If it counted as delivered, the gateway's "did the stream already say
    this?" check could suppress the real reply.
    """
    from gateway.stream_consumer import GatewayStreamConsumer
    from unittest.mock import MagicMock

    adapter = MagicMock()
    adapter.REQUIRES_EDIT_FINALIZE = False
    adapter.MAX_MESSAGE_LENGTH = 4096

    consumer = GatewayStreamConsumer(
        adapter,
        chat_id="-100",
        initial_message_id="9001",
        initial_message_text="⏳ Working…",
    )

    assert consumer.final_content_delivered is False
    assert consumer.has_delivered_text("⏳ Working…") is False
