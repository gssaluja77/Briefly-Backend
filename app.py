import json
import threading
import time
from collections import defaultdict, deque

from dotenv import load_dotenv

load_dotenv()

from flask import Flask, Response, jsonify, request, stream_with_context  # noqa: E402
from flask_cors import CORS  # noqa: E402

from config import (  # noqa: E402
    ALLOWED_ORIGINS,
    GUARD_PROMPT,
    MAX_MESSAGES,
    MAX_TOTAL_CHARS,
    RATE_LIMIT_PER_MINUTE,
    system_prompt,
)
from providers import ProviderError, stream_with_fallback  # noqa: E402
from quota import check_daily_quota, valid_install_id  # noqa: E402

app = Flask(__name__)
CORS(app, origins=ALLOWED_ORIGINS or [r"chrome-extension://.*"])


# --------------------------------------------------------------------------- #
# Best-effort rate limiting (per server instance, per client IP)
# --------------------------------------------------------------------------- #
_hits = defaultdict(deque)
_hits_lock = threading.Lock()


def _client_ip():
    forwarded = request.headers.get("X-Forwarded-For", "")
    return forwarded.split(",")[0].strip() or request.remote_addr or "unknown"


def _rate_limited():
    now = time.monotonic()
    with _hits_lock:
        window = _hits[_client_ip()]
        while window and now - window[0] > 60:
            window.popleft()
        if len(window) >= RATE_LIMIT_PER_MINUTE:
            return True
        window.append(now)
        return False


def _error(message, status, code=None):
    return jsonify({"error": {"message": message, "code": code or status}}), status


def _friendly(exc):
    if exc.status == 429:
        return "All free AI providers are busy or rate-limited right now. Please try again in a minute."
    if exc.status == 413:
        return "This content is too long for the available AI providers."
    if exc.status == 503:
        return "The Briefly server has no AI provider configured."
    return "The AI providers failed to respond. Please try again."


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
@app.get("/")
def health():
    return jsonify({"name": "briefly-backend", "status": "ok", "version": 2})


@app.post("/api/v2/generate")
def generate():
    """Stream a completion as Server-Sent Events.

    Body: {"messages": [{"role": "system"|"user"|"assistant", "content": str}, ...],
           "youtube_url": optional str (Gemini watches the video itself)}
    Events: `meta` {provider, model}, default `message` {"t": chunk}, `error` {message, code}, `done` {}
    """
    if _rate_limited():
        return _error("Too many requests. Please wait a minute.", 429)

    data = request.get_json(silent=True) or {}
    messages = data.get("messages")
    youtube_url = data.get("youtube_url") or None

    if not isinstance(messages, list) or not messages:
        return _error("`messages` must be a non-empty list.", 400)
    if len(messages) > MAX_MESSAGES:
        return _error("Too many messages in this conversation.", 400)

    clean = [{"role": "system", "content": GUARD_PROMPT}]
    for m in messages:
        if not isinstance(m, dict) or m.get("role") not in ("system", "user", "assistant"):
            return _error("Invalid message.", 400)
        if not isinstance(m.get("content"), str):
            return _error("Message content must be a string.", 400)
        clean.append({"role": m["role"], "content": m["content"]})

    if sum(len(m["content"]) for m in clean) > MAX_TOTAL_CHARS:
        return _error("Content is too long.", 413)
    if youtube_url and not str(youtube_url).startswith("https://www.youtube.com/watch?v="):
        return _error("Invalid YouTube URL.", 400)

    over = check_daily_quota(valid_install_id(request.headers.get("X-Briefly-Install")), _client_ip())
    if over:
        return _error(over, 429, "daily_limit")

    try:
        provider, chunks = stream_with_fallback(clean, youtube_url)
    except ProviderError as exc:
        app.logger.warning("All providers failed: %s", exc)
        return _error(_friendly(exc), exc.status or 502)

    def sse():
        yield f"event: meta\ndata: {json.dumps({'provider': provider.name, 'model': provider.model})}\n\n"
        try:
            for text in chunks:
                yield f"data: {json.dumps({'t': text})}\n\n"
        except Exception as exc:  # noqa: BLE001 - report any mid-stream failure to the client
            app.logger.warning("Stream from %s failed: %s", provider.name, exc)
            payload = {"message": "The AI response was interrupted. Please try again.", "code": 502}
            yield f"event: error\ndata: {json.dumps(payload)}\n\n"
            return
        yield "event: done\ndata: {}\n\n"

    return Response(
        stream_with_context(sse()),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/briefly")
def legacy_summarizer():
    """Old (v1.x) endpoint kept so already-installed extensions keep working."""
    if _rate_limited():
        return _error("Too many requests. Please wait a minute.", 429)

    data = request.get_json(silent=True) or {}
    summary_type = data.get("type", "concise")
    content = str(data.get("content", ""))[:100_000]
    system_msg = system_prompt["system_message"] + system_prompt.get(summary_type, system_prompt["concise"])

    over = check_daily_quota(None, _client_ip())
    if over:
        return _error(over, 429, "daily_limit")

    try:
        provider, chunks = stream_with_fallback(
            [{"role": "system", "content": system_msg}, {"role": "user", "content": content}]
        )
        text = "".join(chunks)
    except ProviderError as exc:
        return _error(_friendly(exc), exc.status or 502)
    except Exception:  # noqa: BLE001
        return _error("The AI response was interrupted. Please try again.", 502)

    return jsonify({"choices": [{"message": {"role": "assistant", "content": text}}], "provider": provider.name})


if __name__ == "__main__":
    app.run(debug=True, port=5000, threaded=True)
