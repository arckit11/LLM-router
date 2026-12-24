"""A local server that answers like the OpenAI and Anthropic APIs."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

OPENAI_USAGE = {"prompt_tokens": 1000, "completion_tokens": 200, "total_tokens": 1200,
                "prompt_tokens_details": {"cached_tokens": 400}}
ANTHROPIC_USAGE = {"input_tokens": 600, "output_tokens": 200,
                   "cache_read_input_tokens": 400, "cache_creation_input_tokens": 0}
OPENAI_MODEL = "gpt-4o-mini-2024-07-18"
ANTHROPIC_MODEL = "claude-sonnet-5-6"

requests = []


def completion():
    return {"id": "c1", "object": "chat.completion", "created": 0, "model": OPENAI_MODEL,
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": "Hello there"}}],
            "usage": OPENAI_USAGE}


def chunks(include_usage):
    base = {"id": "c1", "object": "chat.completion.chunk", "created": 0, "model": OPENAI_MODEL}
    for text in ("Hello", " there"):
        yield {**base, "choices": [{"index": 0, "delta": {"content": text},
                                    "finish_reason": None}]}
    if include_usage:
        yield {**base, "choices": [], "usage": OPENAI_USAGE}


def response():
    return {"id": "r1", "object": "response", "created_at": 0, "model": OPENAI_MODEL,
            "status": "completed", "parallel_tool_calls": False, "tool_choice": "auto",
            "tools": [],
            "output": [{"type": "message", "id": "m1", "role": "assistant",
                        "status": "completed",
                        "content": [{"type": "output_text", "text": "Hello there",
                                     "annotations": []}]}],
            "usage": {"input_tokens": 1000, "output_tokens": 200, "total_tokens": 1200,
                      "input_tokens_details": {"cached_tokens": 400},
                      "output_tokens_details": {"reasoning_tokens": 0}}}


def message():
    return {"id": "m1", "type": "message", "role": "assistant", "model": ANTHROPIC_MODEL,
            "content": [{"type": "thinking", "thinking": "hm", "signature": "s"},
                        {"type": "text", "text": "Hello there"}],
            "stop_reason": "end_turn", "stop_sequence": None, "usage": ANTHROPIC_USAGE}


def message_events():
    start = {**message(), "content": [], "stop_reason": None,
             "usage": {**ANTHROPIC_USAGE, "output_tokens": 1}}
    yield {"type": "message_start", "message": start}
    yield {"type": "content_block_start", "index": 0,
           "content_block": {"type": "text", "text": ""}}
    for text in ("Hello", " there"):
        yield {"type": "content_block_delta", "index": 0,
               "delta": {"type": "text_delta", "text": text}}
    yield {"type": "content_block_stop", "index": 0}
    yield {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
           "usage": {"output_tokens": 200}}
    yield {"type": "message_stop"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        requests.append(body)
        if body.get("model") == "boom":
            return self.send_json({"error": {"message": "no such model"}}, 400)
        if self.path.endswith("/chat/completions"):
            if body.get("stream"):
                usage = body.get("stream_options", {}).get("include_usage")
                return self.send_events([(None, c) for c in chunks(usage)], done=True)
            return self.send_json(completion())
        if self.path.endswith("/responses"):
            return self.send_json(response())
        if self.path.endswith("/messages"):
            if body.get("stream"):
                return self.send_events([(e["type"], e) for e in message_events()])
            return self.send_json(message())
        self.send_json({}, 404)

    def send_json(self, data, status=200):
        payload = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def send_events(self, events, done=False):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            for name, data in events:
                prefix = f"event: {name}\n" if name else ""
                self.wfile.write(f"{prefix}data: {json.dumps(data)}\n\n".encode())
            if done:
                self.wfile.write(b"data: [DONE]\n\n")
        except (BrokenPipeError, ConnectionResetError):
            pass  # some tests stop reading a stream early
        self.close_connection = True


def serve():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"
