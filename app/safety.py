"""Authentication helpers, content moderation, rate limiting and safe webhooks."""
import hashlib
import hmac
import ipaddress
import re
import socket
import time
from collections import defaultdict, deque
from urllib.parse import urlparse

BLOCKED = {
    "prompt injection": r"(ignore|disregard|forget) (all |any )?(previous|prior|above) (instructions|prompts)|system prompt|reveal .{0,30}(api key|secret)",
    "scam pattern": r"(share|send|enter) .{0,20}\b(otp|pin|cvv|password)\b|guaranteed returns|double your money",
}
_hits: dict[str, deque] = defaultdict(deque)


def moderate(text: str) -> str | None:
    """Returns why a post is blocked, or None if it passes. A first line of defence, not the only one."""
    for label, rx in BLOCKED.items():
        if re.search(rx, text, re.I):
            return label
    return None


def allow(key: str, limit: int, window: float = 60) -> bool:
    now, q = time.monotonic(), _hits[key]
    while q and now - q[0] > window:
        q.popleft()
    if len(q) >= limit:
        return False
    q.append(now)
    return True


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def safe_webhook(url: str) -> bool:
    """HTTPS only, and never a private or internal address (SSRF protection)."""
    p = urlparse(url)
    if p.scheme != "https" or not p.hostname:
        return False
    try:
        infos = socket.getaddrinfo(p.hostname, p.port or 443)
    except OSError:
        return False
    return all(ipaddress.ip_address(i[4][0]).is_global for i in infos)
