"""
Authentication for the single-user API.

With API_KEY empty, the API is open to this computer only in the sense that it trusts
whoever can reach it, so keep it bound to localhost. With API_KEY set, every request
needs `Authorization: Bearer <API_KEY>`. Browsers cannot set that header on a
WebSocket, so there the key travels as a subprotocol: ["recall", "key.<base64url>"].
"""
import base64
import binascii
import secrets
import time

from fastapi import HTTPException, WebSocketException, status
from starlette.requests import HTTPConnection

from config import settings

WS_PROTOCOL = "recall"

# After this many wrong keys, an address is refused for a while, even with the right one.
MAX_WRONG_KEYS = 10
BLOCK_SECONDS = 15 * 60
_wrong_keys: dict[str, list[float]] = {}


def _address(conn: HTTPConnection) -> str:
    """
    Who is calling. Online, the host's proxy is the direct caller. Its X-Forwarded-For starts
    with whatever the visitor claims, so use the header that the proxy sets itself.
    """
    direct = conn.client.host if conn.client else "unknown"
    return (conn.headers.get("cf-connecting-ip") or direct) if settings.online else direct


def _is_blocked(address: str) -> bool:
    recent = [t for t in _wrong_keys.get(address, []) if t > time.monotonic() - BLOCK_SECONDS]
    if recent:
        _wrong_keys[address] = recent
    else:
        _wrong_keys.pop(address, None)
    return len(recent) >= MAX_WRONG_KEYS


def _count_wrong_key(address: str) -> None:
    if len(_wrong_keys) >= 10_000:  # many addresses at once: forget the oldest, keep memory bounded
        _wrong_keys.pop(next(iter(_wrong_keys)))
    _wrong_keys.setdefault(address, []).append(time.monotonic())


def _offered_key(conn: HTTPConnection) -> str | None:
    header = conn.headers.get("authorization", "")
    if header.startswith("Bearer "):
        return header[7:].strip()
    if conn.scope["type"] == "websocket":
        for protocol in conn.headers.get("sec-websocket-protocol", "").split(","):
            protocol = protocol.strip()
            if protocol.startswith("key."):
                encoded = protocol[4:]
                try:
                    return base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode()
                except (binascii.Error, UnicodeDecodeError):
                    return None
    return None


async def get_current_user(conn: HTTPConnection) -> dict:
    """Reject requests without the right key (when a key is configured)."""
    is_socket = conn.scope["type"] == "websocket"

    # CORS does not cover WebSockets: without this check any web page open in the
    # browser could connect to the voice agent.
    origin = conn.headers.get("origin")
    if is_socket and origin and origin not in settings.allowed_origins:
        raise WebSocketException(code=status.WS_1008_POLICY_VIOLATION, reason="Origin not allowed")

    if not settings.API_KEY:
        return {"id": 1, "username": "default"}

    address = _address(conn)
    if _is_blocked(address):
        if is_socket:
            raise WebSocketException(code=status.WS_1008_POLICY_VIOLATION, reason="Too many wrong keys")
        raise HTTPException(status_code=429, detail="Too many wrong passwords. Try again in 15 minutes.")
    key = _offered_key(conn)
    if key and secrets.compare_digest(key.encode(), settings.API_KEY.encode()):
        return {"id": 1, "username": "user"}
    if key:  # no key at all is just a new visitor
        _count_wrong_key(address)
    if is_socket:
        raise WebSocketException(code=status.WS_1008_POLICY_VIOLATION, reason="Invalid API key")
    raise HTTPException(status_code=401, detail="This server needs an API key. Add it in Settings.")
