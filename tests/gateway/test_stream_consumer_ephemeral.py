"""Streaming a private reply into the pre-claimed ephemeral placeholder.

Streaming is where a private turn is most exposed: the consumer's job is to put
text on screen repeatedly, and almost every one of its recovery routes ends in
``adapter.send()`` — a fresh bubble in the group. For a private turn every one
of those has to resolve to "edit the placeholder, or nothing".
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from gateway.config import Platform
from gateway.session import SessionSource
from gateway.platforms.base import MessageEvent, MessageType
from gateway.stream_consumer import GatewayStreamConsumer, StreamConsumerConfig

PLACEHOLDER_ID = "9001"
RECEIVER = 32500253

DELIVERY_METADATA = {
    # Platform-neutral marker set by inbound normalization; the consumer keys
    # its no-new-messages rule off this rather than a Telegram-specific field.
    "visibility": "sender",
    "telegram_ephemeral": True,
    "telegram_receiver_user_id": RECEIVER,
    "telegram_ephemeral_message_id": PLACEHOLDER_ID,
}


class _RecordingAdapter:
    """A stand-in with the *real* adapter signatures.

    Deliberately not a MagicMock: the consumer decides whether to pass
    ``metadata`` by introspecting ``edit_message``, and ``inspect.signature``
    raises on a bare AsyncMock — so a mock-based adapter silently never
    receives the metadata these tests are about.
    """

    REQUIRES_EDIT_FINALIZE = False
    MAX_MESSAGE_LENGTH = 4096

    def __init__(self, edit_succeeds=True):
        self.sends = []
        self.edits = []
        self.deletes = []
        self.drafts = []
        self._edit_succeeds = edit_succeeds

    async def send(self, chat_id, content, reply_to=None, metadata=None):
        self.sends.append({"content": content, "metadata": metadata})
        return SimpleNamespace(success=True, message_id="new-public-bubble")

    async def edit_message(self, chat_id, message_id, content, *, finalize=False, metadata=None):
        self.edits.append(
            {"message_id": message_id, "content": content,
             "finalize": finalize, "metadata": metadata}
        )
        if not self._edit_succeeds:
            return SimpleNamespace(success=False, message_id=None, error="expired")
        return SimpleNamespace(success=True, message_id=PLACEHOLDER_ID)

    async def delete_message(self, chat_id, message_id, metadata=None):
        self.deletes.append(message_id)
        return True

    async def send_draft(self, chat_id, draft_id, content, metadata=None):
        self.drafts.append(content)
        return SimpleNamespace(success=True, message_id=None)


def _adapter(edit_succeeds=True):
    return _RecordingAdapter(edit_succeeds=edit_succeeds)


def _consumer(adapter, **kwargs):
    return GatewayStreamConsumer(
        adapter,
        chat_id="-1001234567890",
        config=StreamConsumerConfig(edit_interval=0.0, buffer_threshold=1, **kwargs.pop("cfg", {})),
        metadata=dict(DELIVERY_METADATA),
        initial_message_id=PLACEHOLDER_ID,
        **kwargs,
    )


async def _drain(consumer, deltas, final=None):
    """Drive the consumer's delivery path directly, as the other suites do."""
    accumulated = ""
    for delta in deltas:
        accumulated += delta
        await consumer._send_or_edit(accumulated)
    await consumer._send_or_edit(final if final is not None else accumulated, finalize=True)


# ---------------------------------------------------------------------------
# Everything edits the placeholder
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_first_token_edits_the_placeholder_instead_of_sending():
    adapter = _adapter()
    consumer = _consumer(adapter)

    await _drain(consumer, ["your balance ", "is 42"])

    assert adapter.sends == []
    assert adapter.edits
    assert all(e["message_id"] == PLACEHOLDER_ID for e in adapter.edits)


@pytest.mark.asyncio
async def test_every_edit_carries_the_private_delivery_contract():
    """Without it the adapter would route the edit to editMessageText."""
    adapter = _adapter()
    consumer = _consumer(adapter)

    await _drain(consumer, ["hello"])

    assert adapter.edits
    for edit in adapter.edits:
        metadata = edit["metadata"] or {}
        assert metadata.get("telegram_ephemeral") is True
        assert metadata.get("telegram_receiver_user_id") == RECEIVER


@pytest.mark.asyncio
async def test_final_edit_finalizes_the_same_message():
    adapter = _adapter()
    consumer = _consumer(adapter)

    # Final text differs from the last preview, as it does in a real turn —
    # identical text is legitimately skipped as a redundant edit.
    await _drain(consumer, ["your bal"], final="your balance is 42")

    final_edits = [e for e in adapter.edits if e["finalize"]]
    assert final_edits
    assert final_edits[-1]["message_id"] == PLACEHOLDER_ID
    assert adapter.sends == []


@pytest.mark.asyncio
async def test_commentary_does_not_open_a_public_bubble():
    adapter = _adapter()
    consumer = _consumer(adapter)

    await consumer._send_commentary("checking your account…")
    await _drain(consumer, ["balance: 42"])

    assert adapter.sends == []


@pytest.mark.asyncio
async def test_segment_break_does_not_open_a_public_bubble():
    """A tool boundary normally starts a fresh message below the last one."""
    adapter = _adapter()
    consumer = _consumer(adapter)

    await consumer._send_or_edit("looking…")
    await consumer._send_new_chunk("found it", None)
    await consumer._send_or_edit("found it", finalize=True)

    assert adapter.sends == []


@pytest.mark.asyncio
async def test_edit_failure_does_not_fall_back_to_a_public_send():
    """The consumer's fallback path is a fresh send. Not here."""
    adapter = _adapter(edit_succeeds=False)
    consumer = _consumer(adapter)

    await _drain(consumer, ["secret answer"])

    assert adapter.sends == []


@pytest.mark.asyncio
async def test_fresh_final_is_disabled_for_private_turns():
    adapter = _adapter()
    consumer = _consumer(adapter, cfg={"fresh_final_after_seconds": 0.001})
    consumer._message_created_ts = 0.0  # ancient placeholder

    await _drain(consumer, ["done"])

    assert adapter.sends == []
    assert adapter.deletes == []


@pytest.mark.asyncio
async def test_draft_streaming_is_never_used():
    """sendMessageDraft has no receiver_user_id — a draft would be public."""
    adapter = _adapter()
    adapter.supports_draft_streaming = lambda **kwargs: True
    consumer = _consumer(adapter, cfg={"transport": "draft"})

    assert consumer._resolve_draft_streaming() is False

    await _drain(consumer, ["hello"])

    assert adapter.drafts == []


# ---------------------------------------------------------------------------
# The metadata helper
# ---------------------------------------------------------------------------

def test_response_metadata_helper_merges_thread_and_delivery_metadata():
    from gateway.run import GatewayRunner

    runner = object.__new__(GatewayRunner)
    source = SessionSource(
        platform=Platform.TELEGRAM,
        chat_id="-1001234567890",
        chat_type="group",
        thread_id="42",
        user_id="1",
        response_visibility="sender",
    )
    event = MessageEvent(text="hi", message_type=MessageType.COMMAND, source=source)
    event.response_metadata = dict(DELIVERY_METADATA)

    merged = runner._response_metadata_for_event(event)

    assert merged["telegram_ephemeral"] is True
    assert merged["telegram_receiver_user_id"] == RECEIVER
    assert merged["thread_id"] == "42"


def test_response_metadata_helper_is_transparent_for_ordinary_events():
    from gateway.run import GatewayRunner

    runner = object.__new__(GatewayRunner)
    source = SessionSource(
        platform=Platform.TELEGRAM, chat_id="-100", chat_type="group", thread_id="42",
    )
    event = MessageEvent(text="hi", source=source)

    merged = runner._response_metadata_for_event(event)

    assert merged == runner._thread_metadata_for_source(source)
