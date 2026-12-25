# Briefly Backend

A small Flask server for the [Briefly](https://github.com/gssaluja77/Briefly) Chrome extension. It streams AI responses from **free** LLM providers and falls back from one to the next automatically.

## How it works

```
extension ──POST /api/v2/generate──▶ Flask ──▶ Groq (free) ──429/error──▶ Gemini (free) ──▶ OpenRouter (:free)
          ◀──── Server-Sent Events (streamed text) ────┘
```

- **Size-aware routing:** Groq's free tier only fits short content (about 8K tokens per minute), so longer pages skip straight to Gemini.
- **YouTube videos without captions** go to Gemini, which can watch a YouTube URL directly.
- Providers without an API key are skipped.
- Basic protections: CORS limited to Chrome extensions, per-IP rate limiting, input size caps, and a guard prompt so the server isn't a general-purpose chatbot.

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/` | Health check |
| `POST` | `/api/v2/generate` | `{ messages: [{role, content}], youtube_url? }` → SSE stream (`meta`, text chunks, `error`, `done`) |
| `POST` | `/api/briefly` | Legacy v1.x endpoint (non-streaming), kept so older extension versions keep working |

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env          # then add at least one free API key
python app.py                   # http://localhost:5000
```

Free API keys:
- Groq: https://console.groq.com/keys
- Gemini: https://aistudio.google.com/apikey
- OpenRouter: https://openrouter.ai/keys (use a model ending in `:free`)

All settings are listed in [`.env.example`](.env.example).

## Daily limits

Each extension install creates a random, anonymous ID and sends it in the `X-Briefly-Install` header.
The server allows `DAILY_LIMIT_PER_INSTALL` cloud requests per ID per UTC day (default 100), plus a looser
`DAILY_LIMIT_PER_IP` per network (default 300) so generating new IDs doesn't get around it. Requests without
an ID are limited per IP. No accounts or personal data are involved.

On Vercel, connect a free **Upstash Redis** database (Vercel → Storage → Upstash, or set
`UPSTASH_REDIS_REST_URL` / `UPSTASH_REDIS_REST_TOKEN`) so counts are shared across serverless instances.
Without it the limits are counted per instance, which is only a rough cap.

## Deploy (Vercel)

Add the variables from `.env.example` under **Project → Settings → Environment Variables**, then push to `main` (or run `vercel --prod`). Vercel detects the Flask `app` in `app.py`.
