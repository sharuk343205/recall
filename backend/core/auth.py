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

from fastapi import HTTPException, WebSocketException, status
from starlette.requests import HTTPConnection

from config import settings

WS_PROTOCOL = "recall"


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

    key = _offered_key(conn)
    if key and secrets.compare_digest(key.encode(), settings.API_KEY.encode()):
        return {"id": 1, "username": "user"}
    if is_socket:
        raise WebSocketException(code=status.WS_1008_POLICY_VIOLATION, reason="Invalid API key")
    raise HTTPException(status_code=401, detail="This server needs an API key. Add it in Settings.")
