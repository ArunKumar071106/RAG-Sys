"""Request limits and hardening: per-client rate limiting (proxy aware), a server-wide AI budget,
a streamed body size cap, admin authentication and security headers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from pathlib import Path

from fastapi import Header, HTTPException, Request

log = logging.getLogger("rag.api.security")

MIN_ADMIN_TOKEN_CHARS = 32


class RateLimiter:
    """Sliding-window limiter keyed by client IP (in-memory; use a shared store behind multiple workers)."""

    def __init__(self, per_minute: int):
        self.per_minute = per_minute
        self.hits: dict[str, deque[float]] = defaultdict(deque)
        self.lock = threading.Lock()

    def check(self, key: str) -> tuple[bool, int]:
        if self.per_minute <= 0:
            return True, 0
        now = time.monotonic()
        with self.lock:
            window = self.hits[key]
            while window and now - window[0] > 60:
                window.popleft()
            if len(window) >= self.per_minute:
                return False, int(60 - (now - window[0])) + 1
            window.append(now)
            if len(self.hits) > 10_000:  # bound memory
                for k in [k for k, v in self.hits.items() if not v][:5000]:
                    del self.hits[k]
            return True, 0


# ---------------------------------------------------------------------- client address behind proxies
class TrustedProxies:
    """The proxies whose X-Forwarded-For is believed. "*" trusts every peer (a host only reachable through
    its proxy, such as a Hugging Face Space); otherwise IP addresses or CIDR ranges."""

    def __init__(self, entries: list[str]):
        self.any = "*" in entries
        self.networks = []
        for entry in entries:
            if entry and entry != "*":
                try:
                    self.networks.append(ipaddress.ip_network(entry.strip(), strict=False))
                except ValueError:
                    log.warning("Ignoring invalid TRUSTED_PROXIES entry %r", entry)

    def __contains__(self, host: str) -> bool:
        if self.any:
            return True
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            return False
        return any(address in network for network in self.networks)


def client_key(request: Request, trusted: TrustedProxies | None = None) -> str:
    """The client's IP: the peer, or, when the peer is a trusted proxy, the right-most X-Forwarded-For
    address that is not itself a trusted proxy (the left-most entries are whatever the client sent)."""
    peer = request.client.host if request.client else "unknown"
    if trusted is None or peer not in trusted:
        return peer
    forwarded = [h.strip() for h in request.headers.get("x-forwarded-for", "").split(",") if h.strip()]
    if trusted.any:  # one trusted hop: the address our proxy appended
        return forwarded[-1] if forwarded else peer
    for host in reversed(forwarded):
        if host not in trusted:
            return host
    return forwarded[0] if forwarded else peer


def make_rate_limit_dependency(limiter: RateLimiter, trusted: TrustedProxies | None = None):
    async def dependency(request: Request) -> None:
        allowed, retry_after = limiter.check(client_key(request, trusted))
        if not allowed:
            raise HTTPException(status_code=429, detail="Too many requests, please slow down.",
                                headers={"Retry-After": str(retry_after)})
    return dependency


# ---------------------------------------------------------------------- server-wide AI budget
class GlobalBudget:
    """Caps requests that may reach the paid AI service across all clients, per minute and per day, so many
    addresses together cannot run up the bill. 0 turns a limit off."""

    def __init__(self, per_minute: int, per_day: int):
        self.per_minute, self.per_day = per_minute, per_day
        self.minute: deque[float] = deque()
        self.day: deque[float] = deque()
        self.lock = threading.Lock()

    def take(self) -> tuple[bool, int]:
        now = time.monotonic()
        with self.lock:
            for window, span in ((self.minute, 60), (self.day, 86_400)):
                while window and now - window[0] > span:
                    window.popleft()
            if self.per_minute > 0 and len(self.minute) >= self.per_minute:
                return False, int(60 - (now - self.minute[0])) + 1
            if self.per_day > 0 and len(self.day) >= self.per_day:
                return False, int(86_400 - (now - self.day[0])) + 1
            self.minute.append(now)
            if self.per_day > 0:
                self.day.append(now)
            return True, 0


def make_budget_dependency(budget: GlobalBudget):
    async def dependency() -> None:
        allowed, retry_after = budget.take()
        if not allowed:
            raise HTTPException(status_code=503, detail="The assistant is very busy right now. Please try again later.",
                                headers={"Retry-After": str(retry_after)})
    return dependency


# ---------------------------------------------------------------------- body size
class BodySizeLimitMiddleware:
    """Rejects request bodies over max_bytes, whether announced by Content-Length or streamed in chunks."""

    def __init__(self, app, max_bytes: int):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        for name, value in scope.get("headers", []):
            if name == b"content-length":
                if not value.isdigit() or int(value) > self.max_bytes:
                    return await self._reject(send)
        received = 0
        too_large = False

        async def limited_receive():
            nonlocal received, too_large
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    too_large = True
                    raise _BodyTooLarge()
            return message

        started = False
        replaced = False

        async def tracking_send(message):
            nonlocal started, replaced
            if message["type"] == "http.response.start":
                if too_large:  # the app turned our error into its own response (e.g. 400): answer 413 instead
                    replaced = True
                    await self._reject(send)
                    return
                started = True
            if replaced:
                return
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _BodyTooLarge:
            if not started and not replaced:
                await self._reject(send)
        except Exception:
            if too_large and not started and not replaced:  # the app wrapped our error: still a 413
                await self._reject(send)
            else:
                raise

    @staticmethod
    async def _reject(send):
        body = json.dumps({"detail": "Request body too large"}).encode()
        await send({"type": "http.response.start", "status": 413,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


class _BodyTooLarge(Exception):
    pass


# ---------------------------------------------------------------------- admin
def make_admin_dependency(token: str):
    if token and len(token) < MIN_ADMIN_TOKEN_CHARS:
        log.warning("ADMIN_TOKEN is shorter than %d characters: admin endpoints are disabled. Generate one with "
                    "python -c \"import secrets; print(secrets.token_urlsafe(32))\"", MIN_ADMIN_TOKEN_CHARS)
        token = ""

    async def dependency(authorization: str = Header(default="")) -> None:
        if not token:
            raise HTTPException(status_code=503,
                                detail="Admin endpoints are disabled (ADMIN_TOKEN not set or too short)")
        scheme, _, supplied = authorization.partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(supplied.encode(), token.encode()):
            raise HTTPException(status_code=401, detail="Invalid admin token", headers={"WWW-Authenticate": "Bearer"})
    return dependency


# ---------------------------------------------------------------------- headers
_INLINE_SCRIPT = re.compile(r"<script>(.*?)</script>", re.S)


def inline_script_hashes(index_html: Path) -> list[str]:
    """CSP hashes of the page's inline <script> blocks, so they keep running under script-src 'self'."""
    try:
        html = index_html.read_text(encoding="utf-8")
    except OSError:
        return []
    return ["'sha256-" + base64.b64encode(hashlib.sha256(s.encode()).digest()).decode() + "'"
            for s in _INLINE_SCRIPT.findall(html)]


def content_security_policy(frame_ancestors: str, image_hosts: list[str], connect: list[str], script_hashes: list[str]) -> str:
    images = " ".join(f"https://{h}" for h in image_hosts)
    return "; ".join([
        "default-src 'self'",
        "script-src 'self' " + " ".join(script_hashes),
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",  # the page's Google Fonts
        f"img-src 'self' data: blob: {images}".strip(),
        "connect-src 'self' " + " ".join(connect),
        "font-src 'self' data: https://fonts.gstatic.com",
        "media-src 'self'",
        "frame-src https://maps.google.com https://www.google.com",  # the "How to reach us" map
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'self'",
        f"frame-ancestors {frame_ancestors}",
    ]).replace("  ", " ")


PERMISSIONS_POLICY = "camera=(), geolocation=(), payment=(), usb=(), microphone=(self)"


class SecurityHeadersMiddleware:
    """Hardening headers on every response; API answers are never cached, page assets revalidate."""

    def __init__(self, app, page_csp: str):
        self.app = app
        self.page_csp = page_csp.encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        is_api = path.startswith("/api/")

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {k.lower() for k, _ in headers}

                def add(name: bytes, value: bytes):
                    if name not in present:
                        headers.append((name, value))

                add(b"x-content-type-options", b"nosniff")
                add(b"referrer-policy", b"strict-origin-when-cross-origin")
                add(b"permissions-policy", PERMISSIONS_POLICY.encode())
                add(b"cross-origin-opener-policy", b"same-origin")
                if is_api:
                    add(b"cache-control", b"no-store")
                    add(b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'")
                else:
                    add(b"content-security-policy", self.page_csp)
                    if path in ("/", "/index.html") or path.startswith(("/js/", "/css/")):
                        add(b"cache-control", b"no-cache")  # a new version shows on the next visit
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_headers)


# ---------------------------------------------------------------------- chat history
class HistorySigner:
    """Signs each answer the API gives, so earlier "assistant" turns sent back with the next question can be
    checked: a turn the server did not write (a visitor putting words in the assistant's mouth to steer the
    model) is dropped. Without HISTORY_SIGNING_KEY a random key is used, so after a restart earlier answers
    are simply left out of the conversation."""

    def __init__(self, key: str, turn_chars: int):
        if key and len(key) < MIN_ADMIN_TOKEN_CHARS:
            log.warning("HISTORY_SIGNING_KEY is shorter than %d characters: using a random key", MIN_ADMIN_TOKEN_CHARS)
            key = ""
        self.key = key.encode() if key else secrets.token_bytes(32)
        self.turn_chars = turn_chars  # the page sends at most this much of each answer (in code points)

    def sign(self, text: str) -> str:
        prefix = text[: self.turn_chars]
        return hmac.new(self.key, prefix.encode("utf-8", "surrogatepass"), hashlib.sha256).hexdigest()

    def valid(self, text: str, signature: str) -> bool:
        return bool(signature) and hmac.compare_digest(self.sign(text), signature)

    def verified(self, history: list, user_chars: int) -> list:
        """The history with forged assistant turns removed and visitor turns cut to the question limit."""
        kept = []
        for turn in history:
            if turn.role == "assistant":
                if self.valid(turn.content, turn.signature):
                    kept.append(turn)
            else:
                kept.append(turn.model_copy(update={"content": turn.content[:user_chars]}))
        return kept
