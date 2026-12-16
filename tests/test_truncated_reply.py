"""A reply cut off at the output token limit never runs its unfinished last line.

`click 640 105` cut short arrives as `click 640 10`, a valid command at the
wrong point; `type hello world` arrives as `type hello wor`. Each provider
reports the length stop on `timing.truncated`, and the brain drops the last
line of such a reply instead of flushing it.
"""

import asyncio
import json

import httpx

from freefall.providers import _http, anthropic, gemini, openai_compatible, vercel
from freefall.providers.base import Message
from freefall.providers.fake import FakeProvider

from test_brain import make


class TruncatedFake(FakeProvider):
    """Streams its script, then reports a length stop like a real provider."""

    async def stream(self, messages, *, images=(), tools=(), max_tokens=800):
        async for piece in super().stream(messages, images=images, tools=tools, max_tokens=max_tokens):
            yield piece
        self.timing.truncated = True


def run_truncated(script):
    brain, _, backend, _ = make(script, max_turns=1)
    brain.provider = TruncatedFake(script=script, chunk=5)
    printed: list[str] = []
    brain.print = printed.append
    result = asyncio.run(brain.run("test"))
    return result, backend, brain, printed


def test_truncated_reply_drops_the_unfinished_last_line():
    result, backend, brain, printed = run_truncated("click 10 10\nclick 640 10")
    assert [t.command for t in result.timings] == ["click 10 10"]
    assert [e.kind for e in backend.posted].count("mouse_down") == 1
    assert any("cut off at the token limit" in m and "click 640 10" in m for m in printed)


def test_truncated_reply_tells_the_model_what_did_not_run():
    _, _, brain, _ = run_truncated("type hello wor")
    assert any("hit the output limit" in f and "type hello wor" in f for f in brain.feedback)


def test_truncated_reply_with_a_finished_last_line_runs_it():
    # The cut came after the newline: every line is whole, nothing is dropped.
    result, backend, _, printed = run_truncated("click 10 10\n")
    assert [t.command for t in result.timings] == ["click 10 10"]
    assert not any("cut off" in m for m in printed)


def test_complete_reply_still_runs_a_last_line_with_no_newline():
    brain, _, backend, _ = make('click 10 10\ndone "ok"', verify_done=False)
    result = asyncio.run(brain.run("test"))
    assert [t.command for t in result.timings] == ["click 10 10", 'done "ok"']


# ---------------------------------------------------------------- providers


def stream_events(monkeypatch, provider, events) -> str:
    body = "".join(f"data: {json.dumps(e)}\n\n" for e in events)

    async def run():
        transport = httpx.MockTransport(lambda _: httpx.Response(200, text=body))
        async with httpx.AsyncClient(transport=transport) as client:
            monkeypatch.setattr(_http, "client", lambda base_url: client)
            return "".join([s async for s in provider.stream([Message("user", "hi")], max_tokens=10)])

    return asyncio.run(run())


def test_anthropic_reports_max_tokens(monkeypatch):
    events = [
        {"type": "message_start", "message": {"usage": {"input_tokens": 3}}},
        {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "click 640 10"}},
        {"type": "message_delta", "delta": {"stop_reason": "max_tokens"}, "usage": {"output_tokens": 10}},
        {"type": "message_stop"},
    ]
    p = anthropic.AnthropicProvider("m", "k", "https://example.invalid")
    assert stream_events(monkeypatch, p, events) == "click 640 10"
    assert p.timing.truncated is True


def test_anthropic_end_turn_is_not_truncated(monkeypatch):
    events = [
        {"type": "content_block_delta", "delta": {"type": "text_delta", "text": 'done "ok"'}},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 3}},
        {"type": "message_stop"},
    ]
    p = anthropic.AnthropicProvider("m", "k", "https://example.invalid")
    stream_events(monkeypatch, p, events)
    assert p.timing.truncated is False


def test_openai_compatible_reports_length(monkeypatch):
    events = [
        {"choices": [{"delta": {"content": "click 640 10"}, "finish_reason": None}]},
        {"choices": [{"delta": {}, "finish_reason": "length"}]},
    ]
    p = openai_compatible.OpenAICompatibleProvider("m", "k", "https://example.invalid")
    stream_events(monkeypatch, p, events)
    assert p.timing.truncated is True


def test_openai_compatible_stop_is_not_truncated(monkeypatch):
    events = [{"choices": [{"delta": {"content": 'done "ok"'}, "finish_reason": "stop"}]}]
    p = openai_compatible.OpenAICompatibleProvider("m", "k", "https://example.invalid")
    stream_events(monkeypatch, p, events)
    assert p.timing.truncated is False


def test_gemini_reports_max_tokens(monkeypatch):
    events = [
        {"candidates": [{"content": {"parts": [{"text": "type hello wor"}]}}]},
        {"candidates": [{"content": {"parts": []}, "finishReason": "MAX_TOKENS"}]},
    ]
    p = gemini.GeminiProvider("m", "k", "https://example.invalid")
    assert stream_events(monkeypatch, p, events) == "type hello wor"
    assert p.timing.truncated is True


def test_vercel_drops_a_tool_call_cut_off_mid_arguments(monkeypatch):
    events = [
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {"index": 0, "function": {"name": "click", "arguments": '{"x": 10, "y": 10}'}},
                            {"index": 1, "function": {"name": "click", "arguments": '{"x": 640, "y'}},
                        ]
                    },
                    "finish_reason": None,
                }
            ]
        },
        {"choices": [{"delta": {}, "finish_reason": "length"}]},
    ]
    p = vercel.VercelProvider("m", "k", "https://example.invalid")
    lines = [line for line in stream_events(monkeypatch, p, events).splitlines() if line.strip()]
    # The whole call runs; the cut one would have been a bare `click`.
    assert lines == ["click 10 10"]
    assert p.timing.truncated is True
