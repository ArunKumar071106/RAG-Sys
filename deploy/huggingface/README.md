---
title: Arivazhai API
emoji: 🎓
colorFrom: indigo
colorTo: yellow
sdk: docker
app_port: 7860
pinned: false
---

# Arivazhai API

Arivazhai, the AAACET admission assistant: answers questions from the official website
(https://aaaenggcoll.ac.in/). The vectors are in Qdrant Cloud; this Space holds the knowledge base, the search model and
the chat page (plain HTML, CSS and JavaScript).

- Chat page: `/`  (only the chat, for an iframe: `/?embed=1`)
- Health: `/api/health`
- Chat: `POST /api/chat` with `{"message": "Eligibility"}`

Settings are Space secrets and variables (`QDRANT_URL`, `QDRANT_API_KEY`, optionally `GEMINI_API_KEY` or `ANTHROPIC_API_KEY`, and
`CORS_ORIGINS` with the address of any other site that hosts the chat page).

Security settings (see `.env.example`): `ADMIN_TOKEN` must be at least 32 characters (generate one with
`python -c "import secrets; print(secrets.token_urlsafe(32))"`), otherwise the admin endpoints stay off.
`TRUSTED_PROXIES=*` is set in the Dockerfile because a Space is reachable only through Hugging Face's proxy, so each
visitor gets their own rate limit. `LLM_CALLS_PER_MINUTE_GLOBAL` / `LLM_CALLS_PER_DAY_GLOBAL` cap how many questions
can reach the paid AI service in total. Optionally add a `HISTORY_SIGNING_KEY` secret (32+ characters, made the same
way) so conversations keep their earlier answers when the Space restarts. Deployed with `scripts/deploy_hf_space.py` from the project repository.
