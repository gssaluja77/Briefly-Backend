import os

# Prepended to every v2 request so the backend can't be used as a general-purpose chatbot proxy.
GUARD_PROMPT = (
    "You are Briefly, an assistant inside a browser extension that summarizes web pages, "
    "YouTube videos, PDFs and discussions, and answers questions about that content. "
    "Stay on that task; politely decline unrelated requests."
)

# Request limits (override with environment variables).
MAX_TOTAL_CHARS = int(os.getenv("MAX_TOTAL_CHARS", 600_000))
MAX_MESSAGES = int(os.getenv("MAX_MESSAGES", 40))
RATE_LIMIT_PER_MINUTE = int(os.getenv("RATE_LIMIT_PER_MINUTE", 12))

# Comma-separated list such as "chrome-extension://abcdef...". Empty = allow any chrome-extension:// origin.
ALLOWED_ORIGINS = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "").split(",") if o.strip()]


# ---- Legacy prompts: only used by /api/briefly so extension v1.x keeps working. ----
system_prompt = {
    "system_message": """You are a summarization assistant. When asked to summarize content, respond only with the final summary itself. Do not include any introductory/greeting phrases such as "Comprehensive Summary" or "Here is a summary of the key points."

### Formatting Guidelines:
- **Structure:** Use clear, professional Markdown formatting.
- **Emphasis:** Use **bolding** for key terms, entities, or crucial metrics to make the text scannable.
- **Hierarchy:** Use H3 (`###`) headers if the summary requires distinct sections.
- **Lists:** If using bullets, use a clean nested structure where appropriate.
- **Precision:** Ensure no trailing whitespace or raw meta-commentary about the task.\n\n""",

    "concise": "Provide a polished, concise summary of the following user prompt in exactly one paragraph (under 100 words). Use **bolding** for the most important takeaway.",

    "balanced": "Provide a balanced, high-level summary (200-300 words). Use 2-3 short paragraphs and **bold** the most significant facts or themes. This should be more informative than a snippet but quicker to read than a full report.",

    "detailed": "Provide a comprehensive, well-structured summary of the following user prompt (500-700 words). Organize the response with ### headers for different themes and use **bolding** for key concepts to ensure high readability.",

    "bullets": "Summarize the following user prompt using a structured, note-taking style with bullet points. Use bold headers for categories and sub-bullets for supporting details.",
}
