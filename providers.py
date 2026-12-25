"""
Free LLM providers with automatic fallback.

Every provider exposes `open_stream(messages, youtube_url)` which either raises
ProviderError (so the chain can try the next provider) or returns a generator
of text chunks. The HTTP request is made eagerly so rate-limit / auth errors
are detected *before* we start streaming to the client.
"""

import json
import os

import requests

TIMEOUT = (10, 120)  # (connect, read) seconds
# Give up sooner on a stalled model when there is another one to try.
FALLBACK_TIMEOUT = (10, 40)

# Tried in order. Flash-Lite answers fastest; the main Flash model is often overloaded (503) on the free tier.
# The "-latest" aliases never retire. A retired pinned model just returns 404 and is skipped.
DEFAULT_GEMINI_MODELS = "gemini-flash-lite-latest,gemini-3.5-flash,gemini-flash-latest"


class ProviderError(Exception):
    def __init__(self, provider, message, status=None):
        super().__init__(message)
        self.provider = provider
        self.status = status


def _env_int(name, default):
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _iter_sse_data(response):
    """Yield the payload of every `data:` line of a Server-Sent-Events response."""
    for raw in response.iter_lines(decode_unicode=False):
        if not raw:
            continue
        line = raw.decode("utf-8", errors="replace")
        if line.startswith("data:"):
            yield line[5:].strip()


def _error_text(response):
    try:
        body = response.json()
        err = body.get("error", body)
        if isinstance(err, dict):
            return err.get("message") or json.dumps(err)[:300]
        return str(err)[:300]
    except ValueError:
        return response.text[:300]


class OpenAICompatibleProvider:
    """Groq, OpenRouter and any other OpenAI-style /chat/completions API."""

    def __init__(self, name, url, key_env, model_env, default_model, max_chars_env, default_max_chars):
        self.name = name
        self.url = url
        self.api_key = os.getenv(key_env)
        self.model = os.getenv(model_env) or default_model
        self.max_input_chars = _env_int(max_chars_env, default_max_chars)
        self.supports_youtube = False

    @property
    def configured(self):
        return bool(self.api_key and self.model)

    def open_stream(self, messages, youtube_url=None):
        payload = {"model": self.model, "messages": messages, "stream": True}
        if "gpt-oss" in self.model:
            # Reasoning models: keep thinking short so the summary starts quickly.
            payload["reasoning_effort"] = "low"

        try:
            response = requests.post(
                self.url,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                stream=True,
                timeout=TIMEOUT,
            )
        except requests.RequestException as exc:
            raise ProviderError(self.name, f"network error: {exc}") from exc

        if response.status_code != 200:
            message = _error_text(response)
            response.close()
            raise ProviderError(self.name, message, response.status_code)

        def generate():
            with response:
                for data in _iter_sse_data(response):
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except ValueError:
                        continue
                    if chunk.get("error"):
                        raise ProviderError(self.name, str(chunk["error"]))
                    for choice in chunk.get("choices", []):
                        text = (choice.get("delta") or {}).get("content")
                        if text:
                            yield text

        return generate()


class GeminiProvider:
    """Google Gemini (native REST API). The only provider that can watch a YouTube URL."""

    BASE = "https://generativelanguage.googleapis.com/v1beta/models"

    def __init__(self, model, timeout=TIMEOUT):
        self.name = "gemini"
        self.api_key = os.getenv("GEMINI_API_KEY")
        self.model = model
        self.timeout = timeout
        self.max_input_chars = _env_int("GEMINI_MAX_INPUT_CHARS", 600_000)
        self.supports_youtube = True

    @property
    def configured(self):
        return bool(self.api_key)

    @staticmethod
    def to_gemini(messages, youtube_url=None):
        system_parts = []
        contents = []
        for m in messages:
            if m["role"] == "system":
                system_parts.append({"text": m["content"]})
                continue
            role = "model" if m["role"] == "assistant" else "user"
            contents.append({"role": role, "parts": [{"text": m["content"]}]})

        if youtube_url:
            # Attach the video to the first user turn.
            for c in contents:
                if c["role"] == "user":
                    c["parts"].insert(0, {"file_data": {"file_uri": youtube_url}})
                    break

        body = {"contents": contents}
        if system_parts:
            body["systemInstruction"] = {"parts": system_parts}
        return body

    def open_stream(self, messages, youtube_url=None):
        url = f"{self.BASE}/{self.model}:streamGenerateContent?alt=sse"
        try:
            response = requests.post(
                url,
                headers={"x-goog-api-key": self.api_key, "Content-Type": "application/json"},
                json=self.to_gemini(messages, youtube_url),
                stream=True,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise ProviderError(self.name, f"network error: {exc}") from exc

        if response.status_code != 200:
            message = _error_text(response)
            response.close()
            raise ProviderError(self.name, message, response.status_code)

        def generate():
            with response:
                for data in _iter_sse_data(response):
                    try:
                        chunk = json.loads(data)
                    except ValueError:
                        continue
                    if chunk.get("error"):
                        raise ProviderError(self.name, str(chunk["error"]))
                    for cand in chunk.get("candidates", []):
                        for part in (cand.get("content") or {}).get("parts", []):
                            if part.get("text") and not part.get("thought"):
                                yield part["text"]

        return generate()


def _gemini_providers():
    """One provider per model in GEMINI_MODEL (comma-separated), so a busy model falls back to the next."""
    names = [m.strip() for m in (os.getenv("GEMINI_MODEL") or DEFAULT_GEMINI_MODELS).split(",") if m.strip()]
    return [GeminiProvider(m, TIMEOUT if m == names[-1] else FALLBACK_TIMEOUT) for m in names]


def build_providers():
    available = {
        "groq": [OpenAICompatibleProvider(
            name="groq",
            url="https://api.groq.com/openai/v1/chat/completions",
            key_env="GROQ_API_KEY",
            model_env="GROQ_MODEL",
            default_model="openai/gpt-oss-120b",
            max_chars_env="GROQ_MAX_INPUT_CHARS",
            # Groq's free tier allows ~8K tokens/minute, so only short pages fit.
            default_max_chars=20_000,
        )],
        "gemini": _gemini_providers(),
        "openrouter": [OpenAICompatibleProvider(
            name="openrouter",
            url=os.getenv("OPENROUTER_API_URL") or "https://openrouter.ai/api/v1/chat/completions",
            key_env="OPENROUTER_API_KEY",
            model_env="OPENROUTER_API_MODEL",
            default_model=None,
            max_chars_env="OPENROUTER_MAX_INPUT_CHARS",
            default_max_chars=100_000,
        )],
    }
    order = [p.strip() for p in os.getenv("PROVIDER_ORDER", "groq,gemini,openrouter").split(",")]
    return [provider for name in order for provider in available.get(name, [])]


def stream_with_fallback(messages, youtube_url=None):
    """
    Try each configured provider in order. Returns (provider, generator).
    Raises ProviderError summarising every failure if none of them work.
    """
    total_chars = sum(len(m["content"]) for m in messages)
    failures = []  # (provider name, status, message)
    for provider in build_providers():
        if not provider.configured:
            continue
        if youtube_url and not provider.supports_youtube:
            continue
        if total_chars > provider.max_input_chars:
            failures.append((provider.name, 413, "input too long for this provider"))
            continue
        try:
            return provider, provider.open_stream(messages, youtube_url)
        except ProviderError as exc:
            failures.append((provider.name, exc.status, str(exc)))

    if not failures:
        raise ProviderError("none", "No AI provider is configured on the server.", 503)

    statuses = {status for _, status, _ in failures}
    if 429 in statuses:
        status = 429
    elif statuses == {413}:
        status = 413
    else:
        status = 502
    detail = " | ".join(f"{name}: {status or ''} {msg}".strip() for name, status, msg in failures)
    raise ProviderError("all", detail, status)
