"""Abuse guards for the public site: rate limits, input caps, the visitor's identity.

The hosted copy (Render) is open to anyone, and every chat turn costs Gemini free-tier
calls and the instance's 0.1 CPU, so (security review, 2026-11-26):

  - per visitor (IP): at most TURNS_PER_MINUTE agent turns in a sliding minute, and one
    open agent stream at a time;
  - everyone together: at most MAX_AGENT_RUNS agent runs at once;
  - over a limit, the request gets a friendly "busy" answer instead of an error;
  - inputs (search words, chat messages) are refused over MAX_INPUT_CHARS: a search's
    cost grows with its number of words (80 words: ~1 minute of Render's CPU);
  - store suggestions: at most SUGGESTIONS_PER_DAY a day, from everyone together;
  - guest mode: each browser gets an anonymous session cookie (GuestSession), and the
    history and conversations it sees are only its own (no accounts).

The visitor's IP: behind Render's proxy every request comes from the proxy, so the
client's address is read from X-Forwarded-For. The proxy appends the address it saw, so
the last entry is the real one (earlier entries are whatever the client sent, and could
be forged). Locally (no header) it is the socket's address.

Behind Cloudflare (2026-11-28: Cloudflare proxies the site's domain to Render), that last
entry is a Cloudflare server, shared by many visitors: then the visitor is Cloudflare's
CF-Connecting-IP header. It is trusted only when the request really came from one of
Cloudflare's published address ranges (CLOUDFLARE_RANGES); anyone calling Render
directly could send a made-up CF-Connecting-IP and get a fresh rate limit each time.

Pipeline position: user interface -> [guard] -> search / agent.
"""

from __future__ import annotations

import ipaddress
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from contextlib import contextmanager
from dataclasses import dataclass, field

from fastapi import Request
from starlette.datastructures import MutableHeaders
from starlette.requests import cookie_parser

MAX_INPUT_CHARS = 200  # search words, chat messages, exact requests
TURNS_PER_MINUTE = 5  # agent turns per visitor per sliding minute
MAX_AGENT_RUNS = 2  # agent runs at once, for everyone (0.1 CPU, the free Gemini quota)
SUGGESTIONS_PER_DAY = 20  # "Know a store we're missing?" for everyone together
SESSION_COOKIE = "higgs_session"
SESSION_DAYS = 180  # how long a browser keeps its guest session
_SESSION_ID = re.compile(r"^[0-9a-f]{32}$")  # what we hand out: 128 random bits as hex


# Cloudflare's addresses (www.cloudflare.com/ips-v4 and /ips-v6, fetched 2026-11-28).
# They change rarely; if Cloudflare adds a range, visitors behind it share one limit
# until it is added here (safe: never a way around the limit).
CLOUDFLARE_RANGES = [ipaddress.ip_network(n) for n in (
    "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22",
    "141.101.64.0/18", "108.162.192.0/18", "190.93.240.0/20", "188.114.96.0/20",
    "197.234.240.0/22", "198.41.128.0/17", "162.158.0.0/15", "104.16.0.0/13",
    "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22",
    "2400:cb00::/32", "2606:4700::/32", "2803:f800::/32", "2405:b500::/32",
    "2405:8100::/32", "2a06:98c0::/29", "2c0f:f248::/32",
)]  # fmt: skip


def from_cloudflare(address: str) -> bool:
    """Whether an address is one of Cloudflare's servers (CLOUDFLARE_RANGES)."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:  # not an address at all
        return False
    return any(ip in net for net in CLOUDFLARE_RANGES)


def client_ip(request: Request) -> str:
    """The visitor's address (module docstring): CF-Connecting-IP when the request came
    through Cloudflare; else the last X-Forwarded-For entry (added by Render's proxy);
    else the socket's peer (locally)."""
    forwarded = request.headers.get("x-forwarded-for", "")
    hops = [h.strip() for h in forwarded.split(",") if h.strip()]
    peer = hops[-1] if hops else (request.client.host if request.client else "unknown")
    visitor = request.headers.get("cf-connecting-ip", "").strip()
    if visitor and from_cloudflare(peer):
        return visitor
    return peer


@dataclass
class Limits:
    """The limits for one app (tests pass looser ones)."""

    turns_per_minute: int = TURNS_PER_MINUTE
    streams_per_visitor: int = 1
    max_agent_runs: int = MAX_AGENT_RUNS
    _turns: dict[str, deque] = field(default_factory=lambda: defaultdict(deque))
    _streams: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    _runs: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def admit(self, visitor: str) -> str | None:
        """Take a slot for one agent turn, or say why not ("busy": a limit is reached).
        The caller must call release(visitor) when an admitted turn ends."""
        now = time.monotonic()
        with self._lock:
            turns = self._turns[visitor]
            while turns and now - turns[0] > 60:  # the sliding minute
                turns.popleft()
            if (
                len(turns) >= self.turns_per_minute
                or self._streams[visitor] >= self.streams_per_visitor
                or self._runs >= self.max_agent_runs
            ):
                return "busy"
            turns.append(now)
            self._streams[visitor] += 1
            self._runs += 1
            return None

    def release(self, visitor: str) -> None:
        """Give back the slots of a finished (or abandoned) turn."""
        with self._lock:
            self._streams[visitor] = max(0, self._streams[visitor] - 1)
            self._runs = max(0, self._runs - 1)

    @contextmanager
    def turn(self, visitor: str):
        """`with limits.turn(ip) as refused:`: refused is None when admitted (the slot is
        released at the end), else the reason."""
        refused = self.admit(visitor)
        try:
            yield refused
        finally:
            if refused is None:
                self.release(visitor)


def too_long(*texts: str | None) -> bool:
    """Whether any input is over MAX_INPUT_CHARS."""
    return any(t is not None and len(t) > MAX_INPUT_CHARS for t in texts)


# ===== Guest sessions =====
class GuestSession:
    """ASGI middleware: every request gets `request.state.session`, the browser's
    anonymous session id from the SESSION_COOKIE cookie; a browser without a valid one
    gets a new random id, set on the response (HttpOnly: the page's JavaScript never
    sees it; SameSite=Lax: other sites can't send it with their requests; Secure over
    HTTPS). Plain ASGI rather than @app.middleware("http"), so streamed responses
    (server-sent events) pass through untouched."""

    def __init__(self, app) -> None:
        """app: the ASGI app it wraps (FastAPI's add_middleware passes it)."""
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        """Read or make the session id, then pass the request on; a new id's cookie is
        added to the response's headers."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope["headers"])  # raw (name, value) byte pairs, names lowercase
        cookies = cookie_parser(headers.get(b"cookie", b"").decode("latin-1"))
        session = cookies.get(SESSION_COOKIE, "")
        fresh = not _SESSION_ID.match(session)  # missing, or not one of ours
        if fresh:
            session = secrets.token_hex(16)
        scope.setdefault("state", {})["session"] = session  # read as request.state.session
        # Behind Render's proxy the app sees http; the proxy says the visitor used https.
        https = scope.get("scheme") == "https" or headers.get(b"x-forwarded-proto") == b"https"

        async def send_with_cookie(message) -> None:
            """Add Set-Cookie to the response's first message (its status and headers)."""
            if fresh and message["type"] == "http.response.start":
                cookie = (f"{SESSION_COOKIE}={session}; Max-Age={SESSION_DAYS * 86400}; "
                          "Path=/; HttpOnly; SameSite=Lax" + ("; Secure" if https else ""))  # fmt: skip
                MutableHeaders(scope=message).append("set-cookie", cookie)
            await send(message)

        await self.app(scope, receive, send_with_cookie)
