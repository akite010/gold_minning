"""Zero-dependency security primitives: signed HttpOnly session cookies, rate limiting & headers."""

from __future__ import annotations

import base64
from collections import defaultdict, deque
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from typing import Any

from starlette.requests import Request
from starlette.responses import Response

SESSION_COOKIE_NAME = "xstk_session"
SESSION_MAX_AGE_SECONDS = 7 * 24 * 3600  # 7 days


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    pad = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode((data + pad).encode("ascii"))


def resolve_session_secret() -> bytes:
    """Resolve HMAC signing secret from env (stable across restarts when env vars are set)."""
    explicit = os.environ.get("SESSION_SECRET", "").strip()
    if explicit:
        return hashlib.sha256(f"xstk-sess-v1:{explicit}".encode("utf-8")).digest()

    # Derive a stable secret from deployment secrets if SESSION_SECRET wasn't set explicitly
    material = "|".join(
        part
        for part in (
            os.environ.get("ADMIN_PASSWORD", "").strip(),
            os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
            os.environ.get("GDRIVE_FOLDER_ID", "").strip(),
        )
        if part
    )
    if material:
        return hashlib.sha256(f"xstk-derived-v1:{material}".encode("utf-8")).digest()

    # Ephemeral fallback (never a hardcoded constant)
    return secrets.token_bytes(32)


def is_https_request(request: Request) -> bool:
    proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    if proto == "https":
        return True
    if request.url.scheme == "https":
        return True
    return "RENDER_EXTERNAL_URL" in os.environ


def get_client_ip(request: Request) -> str:
    xff = (request.headers.get("x-forwarded-for") or "").strip()
    if xff:
        # Render appends the real client IP at the front of X-Forwarded-For
        first = xff.split(",")[0].strip()
        if first:
            return first
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


class SessionManager:
    """Stateless HMAC-SHA256 signed session cookie with password-fingerprint revocation."""

    def __init__(self, secret_key: bytes | None = None, max_age: int = SESSION_MAX_AGE_SECONDS):
        self._secret = secret_key or resolve_session_secret()
        self.max_age = int(max_age)

    def create_token(self, player_id: int, pw_fingerprint: str) -> str:
        payload = {
            "uid": int(player_id),
            "pwv": str(pw_fingerprint),
            "exp": int(time.time()) + self.max_age,
        }
        body = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        sig = _b64url_encode(
            hmac.new(self._secret, body.encode("ascii"), hashlib.sha256).digest()
        )
        return f"{body}.{sig}"

    def verify_token(self, token: str | None) -> dict[str, Any] | None:
        if not token or "." not in token:
            return None
        try:
            body, sig = token.split(".", 1)
            expected_sig = _b64url_encode(
                hmac.new(self._secret, body.encode("ascii"), hashlib.sha256).digest()
            )
            if not hmac.compare_digest(sig, expected_sig):
                return None
            payload = json.loads(_b64url_decode(body).decode("utf-8"))
            if not isinstance(payload, dict):
                return None
            if int(payload.get("exp", 0)) < int(time.time()):
                return None
            uid = int(payload["uid"])
            pwv = str(payload.get("pwv", ""))
            return {"uid": uid, "pwv": pwv}
        except Exception:
            return None

    def set_cookie(self, response: Response, request: Request, player_id: int, pw_fingerprint: str) -> None:
        token = self.create_token(player_id=player_id, pw_fingerprint=pw_fingerprint)
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=token,
            max_age=self.max_age,
            httponly=True,
            samesite="lax",
            secure=is_https_request(request),
            path="/",
        )

    def clear_cookie(self, response: Response, request: Request) -> None:
        response.delete_cookie(
            key=SESSION_COOKIE_NAME,
            path="/",
            httponly=True,
            samesite="lax",
            secure=is_https_request(request),
        )


class RateLimiter:
    """Thread-safe in-memory sliding-window rate limiter keyed by (bucket, client_ip)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._last_prune = time.monotonic()

    def allow(self, bucket: str, client_ip: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds)."""
        now = time.monotonic()
        cutoff = now - window_seconds
        key = (bucket, client_ip)
        with self._lock:
            q = self._events[key]
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= limit:
                retry_after = max(1, int(q[0] + window_seconds - now) + 1)
                return False, retry_after
            q.append(now)

            # Periodic memory cleanup so stale IPs don't accumulate
            if now - self._last_prune > 300:
                self._last_prune = now
                stale_keys = [k for k, dq in self._events.items() if not dq or dq[-1] < now - 3600]
                for k in stale_keys:
                    self._events.pop(k, None)
        return True, 0


def apply_security_headers(response: Response, request: Request) -> Response:
    """Attach standard browser hardening headers to every HTTP response."""
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if is_https_request(request):
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    path = request.url.path
    if path.startswith("/api/") or path in ("/", "/login"):
        response.headers.setdefault("Cache-Control", "no-store, no-cache, must-revalidate, private")
        response.headers.setdefault("Pragma", "no-cache")
    elif path.startswith("/static/") and (path.endswith(".js") or path.endswith(".css")):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response
