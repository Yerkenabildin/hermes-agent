"""Bounding a private reply that doesn't fit one ephemeral message.

The ordinary send path splits an overlong reply across several messages. That
is not available privately: each extra message needs its own anchor, and the
15-second window closed long before a long answer finished generating. So the
answer is cut and the user is told — never silently clipped, and never
continued into the group.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from gateway.config import Platform, PlatformConfig
from tests.gateway._plugin_adapter_loader import load_plugin_adapter

TelegramAdapter = load_plugin_adapter("telegram").TelegramAdapter

LIMIT = TelegramAdapter.MAX_MESSAGE_LENGTH


def _adapter():
    adapter = object.__new__(TelegramAdapter)
    adapter.platform = Platform.TELEGRAM
    adapter.config = PlatformConfig(
        enabled=True, token="***",
        extra={"ephemeral": {"enabled": True, "commands": ["private"]}},
    )
    adapter._load_ephemeral_config()
    adapter._disable_link_previews = False
    adapter._bot = MagicMock()
    adapter._bot.do_api_request = AsyncMock(return_value=True)
    return adapter


def _utf16_len(text):
    from gateway.platforms.base import utf16_len

    return utf16_len(text)


def test_text_within_the_limit_is_untouched():
    adapter = _adapter()
    text = "x" * (LIMIT - 10)

    assert adapter._fit_ephemeral_text(text) == text


def test_text_at_the_limit_is_untouched():
    adapter = _adapter()
    text = "x" * LIMIT

    assert adapter._fit_ephemeral_text(text) == text


def test_overlong_text_is_cut_and_the_user_is_told():
    adapter = _adapter()

    fitted = adapter._fit_ephemeral_text("x" * (LIMIT * 3))

    assert _utf16_len(fitted) <= LIMIT
    assert fitted.endswith(TelegramAdapter.EPHEMERAL_TRUNCATION_NOTICE)
    assert "truncat" in fitted.lower()


def test_the_notice_points_somewhere_the_answer_can_actually_continue():
    """Silently losing the tail is worse than saying where to get it."""
    notice = TelegramAdapter.EPHEMERAL_TRUNCATION_NOTICE.lower()

    assert "directly" in notice or "dm" in notice


def test_astral_characters_do_not_overshoot_the_wire_limit():
    """Emoji cost two UTF-16 units each, so a codepoint slice isn't enough."""
    adapter = _adapter()

    fitted = adapter._fit_ephemeral_text("🙂" * LIMIT)

    assert _utf16_len(fitted) <= LIMIT


def test_truncation_never_splits_a_surrogate_pair():
    adapter = _adapter()

    fitted = adapter._fit_ephemeral_text("🙂" * LIMIT)

    # Re-encoding round-trips only if every pair is intact.
    assert fitted.encode("utf-16", "surrogatepass").decode("utf-16") == fitted


def test_truncation_is_deterministic():
    adapter = _adapter()
    text = "hello world " * 2000

    assert adapter._fit_ephemeral_text(text) == adapter._fit_ephemeral_text(text)


@pytest.mark.asyncio
async def test_an_overlong_edit_is_one_call_not_a_split():
    adapter = _adapter()
    metadata = {
        "telegram_ephemeral": True,
        "telegram_receiver_user_id": 32500253,
        "telegram_ephemeral_message_id": 9001,
    }

    result = await adapter.edit_message("-100", "9001", "x" * 9000, finalize=True, metadata=metadata)

    assert result.success is True
    assert adapter._bot.do_api_request.await_count == 1
