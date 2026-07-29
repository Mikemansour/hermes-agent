"""Regression coverage for partial Telegram overflow delivery."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from gateway.config import PlatformConfig
from gateway.platforms.base import SendResult, utf16_len
from gateway.stream_consumer import GatewayStreamConsumer
from plugins.platforms.telegram.adapter import TelegramAdapter


def _message(message_id: int | str) -> SimpleNamespace:
    return SimpleNamespace(message_id=message_id)


class _FloodError(Exception):
    retry_after = 270


@pytest.fixture
def telegram_adapter() -> TelegramAdapter:
    adapter = TelegramAdapter(PlatformConfig(enabled=True, token="fake-token"))
    adapter._bot = MagicMock()
    object.__setattr__(adapter, "MAX_MESSAGE_LENGTH", 160)
    return adapter


@pytest.mark.asyncio
async def test_edit_overflow_split_reports_success_when_all_continuations_land(telegram_adapter):
    """Complete overflow delivery keeps the existing successful contract."""
    content = "word " * 120
    telegram_adapter._bot.edit_message_text = AsyncMock(return_value=True)
    telegram_adapter._bot.send_message = AsyncMock(
        side_effect=[_message(202), _message(203), _message(204), _message(205)]
    )

    result = await telegram_adapter._edit_overflow_split(
        "12345", "201", content, finalize=False, metadata={"thread_id": "77"}
    )

    assert result.success is True
    assert result.message_id == result.continuation_message_ids[-1]
    assert result.raw_response is None
    assert telegram_adapter._bot.edit_message_text.await_count == 1
    assert telegram_adapter._bot.send_message.await_count == len(result.continuation_message_ids)
    for call in telegram_adapter._bot.send_message.await_args_list:
        assert call.kwargs["message_thread_id"] == 77


@pytest.mark.asyncio
async def test_edit_overflow_split_reports_later_partial_failure_after_some_continuations_land(telegram_adapter):
    """Partial metadata tracks the last delivered continuation before failure."""
    content = "word " * 120
    telegram_adapter._bot.edit_message_text = AsyncMock(return_value=True)
    telegram_adapter._bot.send_message = AsyncMock(
        side_effect=[
            _message(202),
            RuntimeError("telegram send failed"),
            RuntimeError("telegram send failed"),
        ]
    )

    result = await telegram_adapter._edit_overflow_split(
        "12345", "201", content, finalize=False, metadata={"thread_id": "77"}
    )

    assert result.success is False
    assert result.message_id == "202"
    assert result.raw_response["partial_overflow"] is True
    assert result.raw_response["delivered_chunks"] == 2
    assert result.raw_response["last_message_id"] == "202"
    assert result.continuation_message_ids == ("202",)


@pytest.mark.asyncio
async def test_edit_overflow_split_reports_partial_failure_when_continuation_fails(telegram_adapter):
    """A failed continuation must not be reported as final delivery."""
    content = "word " * 120
    telegram_adapter._bot.edit_message_text = AsyncMock(return_value=True)
    telegram_adapter._bot.send_message = AsyncMock(
        side_effect=[RuntimeError("telegram send failed"), RuntimeError("telegram send failed")]
    )

    result = await telegram_adapter._edit_overflow_split(
        "12345", "201", content, finalize=False, metadata={"thread_id": "77"}
    )

    assert result.success is False
    assert result.retryable is True
    assert result.error == "overflow_continuation_failed"
    assert result.message_id == "201"
    assert result.raw_response["partial_overflow"] is True
    assert result.raw_response["delivered_chunks"] == 1
    assert result.raw_response["total_chunks"] > 1
    assert result.raw_response["last_message_id"] == "201"
    assert result.raw_response["delivered_prefix"]
    assert result.continuation_message_ids == ()


@pytest.mark.asyncio
async def test_stream_consumer_fallback_sends_tail_after_partial_overflow():
    """A partial overflow edit enters fallback instead of marking final delivered."""
    adapter = MagicMock()
    adapter.MAX_MESSAGE_LENGTH = 4096
    adapter.edit_message = AsyncMock(
        return_value=SendResult(
            success=False,
            message_id="preview-1",
            error="overflow_continuation_failed",
            retryable=True,
            raw_response={
                "partial_overflow": True,
                "delivered_chunks": 1,
                "total_chunks": 2,
                "last_message_id": "preview-1",
                "delivered_prefix": "hello ",
            },
        )
    )
    adapter.send = AsyncMock(return_value=SendResult(success=True, message_id="tail-1"))
    adapter.delete_message = AsyncMock(return_value=True)

    consumer = GatewayStreamConsumer(adapter, "chat-1", metadata={"thread_id": "77"})
    consumer._message_id = "preview-1"
    consumer._last_sent_text = "hello "

    ok = await consumer._send_or_edit("hello world", finalize=True)

    assert ok is False
    assert consumer.final_response_sent is False
    assert consumer.final_content_delivered is False
    assert consumer._fallback_final_send is True
    assert consumer._fallback_prefix == "hello "

    await consumer._send_fallback_final("hello world")

    adapter.send.assert_awaited_once()
    assert adapter.send.await_args.kwargs["content"] == "world"
    assert adapter.send.await_args.kwargs["metadata"] == {
        "thread_id": "77",
        "notify": True,
        "stream_final": True,
    }
    adapter.delete_message.assert_not_awaited()
    assert consumer.final_response_sent is True
    assert consumer.final_content_delivered is True


@pytest.mark.asyncio
async def test_edit_overflow_split_reports_source_exact_prefix_and_remaining_tail(telegram_adapter):
    """Partial overflow metadata must map back to the original source text.

    ``truncate_message`` strips whitespace between chunks. Joining delivered
    chunk text creates a visually similar string that is not necessarily a
    prefix of the original response, which makes fallback resend the whole
    answer. The adapter now reports source offsets instead.
    """
    content = "word " * 90
    chunk_spans = telegram_adapter.truncate_message_with_source_offsets(
        content, telegram_adapter.MAX_MESSAGE_LENGTH, len_fn=utf16_len
    )
    assert len(chunk_spans) >= 3

    telegram_adapter._bot.edit_message_text = AsyncMock(return_value=True)
    telegram_adapter._bot.send_message = AsyncMock(
        side_effect=[_message(202), _FloodError("Flood control exceeded")]
    )

    result = await telegram_adapter._edit_overflow_split(
        "12345", "201", content, finalize=False, metadata={"thread_id": "77"}
    )

    assert result.success is False
    raw = result.raw_response
    source_end = raw["delivered_source_end"]
    assert raw["delivered_prefix"] == content[:source_end]
    assert raw["remaining_text"] == content[source_end:].lstrip()
    assert content.startswith(raw["delivered_prefix"])
    assert raw["remaining_text"]
    assert raw["remaining_text"] != content


@pytest.mark.asyncio
async def test_stream_consumer_prefers_remaining_text_over_untrusted_prefix():
    """When the adapter provides an explicit tail, send that, not a guessed diff."""
    adapter = MagicMock()
    adapter.MAX_MESSAGE_LENGTH = 4096
    adapter.edit_message = AsyncMock(
        return_value=SendResult(
            success=False,
            message_id="preview-1",
            error="overflow_continuation_failed",
            retryable=True,
            raw_response={
                "partial_overflow": True,
                "delivered_chunks": 2,
                "total_chunks": 3,
                "last_message_id": "preview-1",
                # Deliberately not a prefix. The old fallback would resend all.
                "delivered_prefix": "broken-prefix",
                "remaining_text": "only the missing tail",
            },
        )
    )
    adapter.send = AsyncMock(return_value=SendResult(success=True, message_id="tail-1"))
    adapter.delete_message = AsyncMock(return_value=True)

    consumer = GatewayStreamConsumer(adapter, "chat-1", metadata={"thread_id": "77"})
    consumer._message_id = "preview-1"
    consumer._last_sent_text = "broken-prefix"

    ok = await consumer._send_or_edit("full final answer", finalize=True)

    assert ok is False
    assert consumer._fallback_final_send is True
    assert consumer._fallback_remaining_text == "only the missing tail"

    await consumer._send_fallback_final("full final answer")

    adapter.send.assert_awaited_once()
    assert adapter.send.await_args.kwargs["content"] == "only the missing tail"
    assert consumer._fallback_remaining_text is None
    assert consumer._fallback_remaining_scope_text is None


@pytest.mark.asyncio
async def test_stream_consumer_remaining_text_keeps_suffix_beyond_failed_slice():
    """A tail reported for one sealed slice must not drop later accumulated text."""
    adapter = MagicMock()
    adapter.MAX_MESSAGE_LENGTH = 4096
    adapter.edit_message = AsyncMock(
        return_value=SendResult(
            success=False,
            message_id="preview-1",
            error="overflow_continuation_failed",
            retryable=True,
            raw_response={
                "partial_overflow": True,
                "delivered_chunks": 1,
                "total_chunks": 2,
                "last_message_id": "preview-1",
                "delivered_prefix": "sealed ",
                "remaining_text": "slice tail",
            },
        )
    )
    adapter.send = AsyncMock(return_value=SendResult(success=True, message_id="tail-1"))
    adapter.delete_message = AsyncMock(return_value=True)

    consumer = GatewayStreamConsumer(adapter, "chat-1")
    consumer._message_id = "preview-1"

    failed_slice = "sealed slice tail"
    final_accumulated = failed_slice + "\nrest of answer"
    ok = await consumer._send_or_edit(failed_slice, finalize=True)

    assert ok is False

    await consumer._send_fallback_final(final_accumulated)

    adapter.send.assert_awaited_once()
    assert adapter.send.await_args.kwargs["content"] == "slice tail\nrest of answer"


def test_reset_segment_state_clears_partial_overflow_tail():
    consumer = GatewayStreamConsumer(MagicMock(), "chat-1")
    consumer._fallback_remaining_text = "stale tail"
    consumer._fallback_remaining_scope_text = "old scope"

    consumer._reset_segment_state()

    assert consumer._fallback_remaining_text is None
    assert consumer._fallback_remaining_scope_text is None


@pytest.mark.asyncio
async def test_stream_send_long_retry_after_fails_fast(telegram_adapter):
    """A 270s Telegram RetryAfter should not block stream finalization."""
    telegram_adapter._bot.send_message = AsyncMock(
        side_effect=_FloodError("Flood control exceeded. Retry in 270 seconds")
    )

    result = await telegram_adapter.send("12345", "hello", metadata={"stream_final": True})

    assert result.success is False
    assert result.retryable is True
    assert result.retry_after == 270.0
    assert result.error == "flood_control:270.0"
    telegram_adapter._bot.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_non_stream_send_long_retry_after_still_retries(telegram_adapter, monkeypatch):
    """Ordinary sends keep the legacy RetryAfter sleep/retry behavior."""
    sleep = AsyncMock()
    monkeypatch.setattr("plugins.platforms.telegram.adapter.asyncio.sleep", sleep)
    telegram_adapter._bot.send_message = AsyncMock(
        side_effect=[
            _FloodError("Flood control exceeded. Retry in 270 seconds"),
            _message(300),
        ]
    )

    result = await telegram_adapter.send("12345", "hello")

    assert result.success is True
    assert result.message_id == "300"
    sleep.assert_awaited_once_with(270.0)
    assert telegram_adapter._bot.send_message.await_count == 2
