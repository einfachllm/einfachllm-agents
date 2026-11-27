"""A scripted OpenAI-compatible model for the end-to-end test.

It plays the Helm agent's model with a fixed script, so the test checks the
wiring (app -> agent -> gateway -> tool server, the confirmation round trip)
and not a model's judgment:

- "roll back ..." -> helm__rollback_release(dry_run=true), then the real call
  (which the agent pauses for the person's yes), then a closing sentence that
  says whether it ran or was declined;
- anything else   -> helm__release_status, then a sentence with its result.

    python fake_model.py 11434
"""

from __future__ import annotations

import json
import re
import sys
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ARGS = {"name": "web", "namespace": "demo"}


def tool_name(tools: list, suffix: str) -> str:
    for t in tools or []:
        name = t.get("function", {}).get("name", "")
        if name.endswith(suffix):
            return name
    raise ValueError(f"no tool ending in {suffix}; offered: {[t.get('function', {}).get('name') for t in tools or []]}")


def reply(body: dict) -> dict:
    """The next assistant message: a tool call or text."""
    messages = body.get("messages", [])
    tools = body.get("tools", [])
    last = messages[-1]
    if last.get("role") == "user":
        text = last.get("content")
        if isinstance(text, list):
            text = " ".join(p.get("text", "") for p in text if isinstance(p, dict))
        if "roll back" in (text or "").lower():
            return call(tool_name(tools, "rollback_release"), {**ARGS, "revision": 1, "dry_run": True})
        return call(tool_name(tools, "release_status"), ARGS)
    if last.get("role") == "tool":
        previous = next(m for m in reversed(messages) if m.get("role") == "assistant" and m.get("tool_calls"))
        fn = previous["tool_calls"][0]["function"]
        args = json.loads(fn["arguments"])
        result = str(last.get("content"))
        if fn["name"].endswith("rollback_release") and args.get("dry_run"):
            return call(fn["name"], {**ARGS, "revision": 1, "dry_run": False})
        if fn["name"].endswith("rollback_release"):
            if "Rollback was a success" in result:
                return text_msg("Rolled back release web in namespace demo to revision 1.")
            return text_msg("I did not roll back release web in namespace demo: " + result[:200])
        if fn["name"].endswith("release_status"):
            match = re.search(r'\\?"status\\?":\s*\\?"(\w+)', result)
            status = match.group(1) if match else "unknown"
            return text_msg(f"Release web in namespace demo is {status}.")
    return text_msg("Done.")


def call(name: str, args: dict) -> dict:
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [{"id": "call_" + uuid.uuid4().hex[:12], "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}],
    }


def text_msg(text: str) -> dict:
    return {"role": "assistant", "content": text}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        sys.stderr.write("fake-model: " + fmt % args + "\n")

    def _json(self, status: int, obj: dict) -> None:
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.endswith("/models"):
            return self._json(200, {"object": "list", "data": [{"id": "fake-tools", "object": "model"}]})
        if self.path.endswith("/api/tags"):
            return self._json(200, {"models": [{"name": "fake-tools"}]})
        return self._json(404, {"error": "not found"})

    def do_POST(self):
        if not self.path.endswith("/chat/completions"):
            return self._json(404, {"error": "not found"})
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", "0"))))
        try:
            msg = reply(body)
        except Exception as e:  # noqa: BLE001 - surfaced to the test log
            return self._json(400, {"error": {"message": str(e)}})
        finish = "tool_calls" if msg.get("tool_calls") else "stop"
        created = int(time.time())
        base = {"id": "chatcmpl-" + uuid.uuid4().hex[:12], "created": created, "model": body.get("model", "fake-tools")}
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        if not body.get("stream"):
            return self._json(200, {**base, "object": "chat.completion", "usage": usage,
                                    "choices": [{"index": 0, "message": msg, "finish_reason": finish}]})
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        delta = dict(msg)
        if delta.get("tool_calls"):
            delta["tool_calls"] = [{**tc, "index": i} for i, tc in enumerate(delta["tool_calls"])]
        chunks = [
            {**base, "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
            {**base, "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {}, "finish_reason": finish}], "usage": usage},
        ]
        for c in chunks:
            self.wfile.write(f"data: {json.dumps(c)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
