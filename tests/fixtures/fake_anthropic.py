"""A fake Anthropic Messages API server for the driver contract tests.

A stdlib HTTP server on 127.0.0.1 and a random port, running in a thread. Each test scripts the
replies in order; the server records every request (path, headers, parsed JSON body). It checks
nothing about the request itself: the tests read `requests` and assert on it.

    with fake_anthropic([tool_use_reply(...), text_reply("done")]) as fake:
        driver = AnthropicDriver(base_url=fake.url, api_key="test-key")
        ...
        fake.requests[0].body["tools"]

A reply is a `Reply(status, body, headers)`. When the script runs out the server answers 500 with an
error body and counts the extra request in `unscripted`, so a test that makes one request too many
fails on `fake.unscripted == 0` instead of hanging.

This is a hand-written copy of the response shapes in the Claude API reference. It proves the
driver follows that protocol. It does not prove the live API behaves the same.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


@dataclass
class Reply:
    status: int = 200
    body: dict[str, Any] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    raw: bytes | None = None  # sent as the body instead of `body` (for a reply that is not JSON)


@dataclass
class Recorded:
    path: str
    headers: dict[str, str]  # keys lower-cased
    body: dict[str, Any]


class FakeAnthropic:
    def __init__(self, replies: Sequence[Reply]) -> None:
        self._replies = list(replies)
        self.requests: list[Recorded] = []
        self.unscripted = 0
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host!s}:{port}"

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # silence stderr
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("content-length", "0"))
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    body = json.loads(raw)
                except ValueError:
                    body = {"_unparsed": raw.decode("utf-8", "replace")}
                headers = {k.lower(): v for k, v in self.headers.items()}
                with fake._lock:
                    fake.requests.append(Recorded(self.path, headers, body))
                    if fake._replies:
                        reply = fake._replies.pop(0)
                    else:
                        fake.unscripted += 1
                        reply = error_reply(500, "api_error", "fake server: no scripted reply")
                payload = (
                    reply.raw if reply.raw is not None else json.dumps(reply.body).encode("utf-8")
                )
                self.send_response(reply.status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(payload)))
                for k, v in reply.headers.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(payload)

        return Handler

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


@contextmanager
def fake_anthropic(replies: Sequence[Reply]) -> Iterator[FakeAnthropic]:
    fake = FakeAnthropic(replies)
    fake.start()
    try:
        yield fake
    finally:
        fake.stop()


# ---- reply builders -----------------------------------------------------------------------------
def text_block(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def tool_use_block(tool_id: str, name: str, tool_input: dict[str, Any]) -> dict[str, Any]:
    return {"type": "tool_use", "id": tool_id, "name": name, "input": tool_input}


def thinking_block(signature: str = "sig-abc123", **extra: Any) -> dict[str, Any]:
    """A thinking block as the API returns it on models that omit the thinking text. `extra` adds
    fields the SDK types do not know, to prove the driver resends the raw block."""
    return {"type": "thinking", "thinking": "", "signature": signature, **extra}


def message_reply(
    content: list[dict[str, Any]],
    stop_reason: str = "end_turn",
    *,
    input_tokens: int = 100,
    output_tokens: int = 20,
    cache_read: int = 0,
    cache_write: int = 0,
    model: str = "claude-opus-5-6",
) -> Reply:
    return Reply(
        200,
        {
            "id": "msg_fake",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": content,
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cache_read_input_tokens": cache_read,
                "cache_creation_input_tokens": cache_write,
            },
        },
    )


def tool_use_reply(*blocks: dict[str, Any], **kw: Any) -> Reply:
    return message_reply(list(blocks), "tool_use", **kw)


def text_reply(text: str, **kw: Any) -> Reply:
    return message_reply([text_block(text)], "end_turn", **kw)


def error_reply(
    status: int, error_type: str, message: str, headers: dict[str, str] | None = None
) -> Reply:
    return Reply(
        status,
        {"type": "error", "error": {"type": error_type, "message": message}},
        headers or {},
    )
