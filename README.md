# Multi-Page Facebook Comment Watcher + Meta Token Watchdog

Zero-dependency GitHub Actions automation covering multiple Facebook Pages with:
- Page-native first comments & human replies (up to 2 turns/thread, 3-minute age buffer, hardened anti-slop).
- 4-model free LLM chain: `gemini-3.5-flash-lite` -> `gemini-2.5-flash` -> Groq `openai/gpt-oss-120b` -> Groq `qwen/qwen3.8-27b`.
- Daily Meta Page Token Watchdog (`token_watchdog.yml`) that checks token validity, permanent vs. expiring timestamps, and emails alerts 7 days before expiry.

## Required GitHub Actions Secrets
- Any subset of Page tokens you want active: `FB_TOKEN_CREEPTOONS`, `FB_TOKEN_OURCOZYORBIT`, `FB_TOKEN_ASMR_RESTORATION`, `FB_TOKEN_ODDLY_ENCOUNTERED`, `FB_TOKEN_UNTAMED_HABITS`, `FB_TOKEN_CHEMISTRY_ONLY`
- LLM keys: `GEMINI_API_KEY`, `GROQ_API_KEY`
- Email alerts (for Token Watchdog): `SMTP_USERNAME`, `SMTP_PASSWORD`, `NOTIFY_EMAIL_TO`
