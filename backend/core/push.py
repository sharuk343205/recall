"""
Push notification support using Web Push API with VAPID keys.
The keys come from the environment or, if none are set there, are made once and kept in the database.
"""
import base64
import json
import logging
import asyncpg
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from pywebpush import webpush, WebPushException

from config import settings

logger = logging.getLogger(__name__)


def _new_keys() -> tuple[str, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    private = key.private_numbers().private_value.to_bytes(32, "big")
    public = key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return tuple(base64.urlsafe_b64encode(k).decode().rstrip("=") for k in (private, public))


async def load_vapid_keys(pool: asyncpg.Pool) -> None:
    """Called at startup. Browsers are tied to the key they subscribed with, so it must stay the same."""
    if settings.VAPID_PRIVATE_KEY and settings.VAPID_PUBLIC_KEY:
        return
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO push_keys (private_key, public_key) VALUES ($1, $2) ON CONFLICT DO NOTHING", *_new_keys())
        row = await conn.fetchrow("SELECT private_key, public_key FROM push_keys")
    settings.VAPID_PRIVATE_KEY, settings.VAPID_PUBLIC_KEY = row


def ensure_vapid_keys() -> tuple[str, str]:
    private_key = settings.VAPID_PRIVATE_KEY
    public_key = settings.VAPID_PUBLIC_KEY
    
    if not private_key or not public_key:
        raise ValueError("VAPID keys not configured. Set VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY in environment.")
    
    return private_key, public_key


class SubscriptionGone(Exception):
    """The browser dropped this subscription; it will never work again."""


def _subject() -> str:
    # Apple refuses made-up addresses, so online the web page's own address is the contact.
    if settings.online and (not settings.VAPID_SUBJECT or settings.VAPID_SUBJECT.endswith("@recall.local")):
        return settings.allowed_origins[0]
    subject = settings.VAPID_SUBJECT or "admin@recall.local"
    return subject if subject.startswith(("mailto:", "https:")) else f"mailto:{subject}"


def send_push_notification(subscription_info: dict, title: str, body: str, url: str = "/") -> bool:
    """
    Send one push message (blocking). Returns False on a temporary failure and raises
    SubscriptionGone when the subscription should be deleted.
    """
    private_key, _ = ensure_vapid_keys()
    try:
        webpush(
            subscription_info=subscription_info,
            data=json.dumps({"title": title, "body": body, "url": url}),
            vapid_private_key=private_key,
            vapid_claims={"sub": _subject()},
            ttl=43200,
        )
        return True
    except WebPushException as e:
        status = getattr(e.response, "status_code", None)
        if status in (404, 410):
            raise SubscriptionGone() from e
        logger.error("Push failed (%s): %s", status, e)
        return False
    except Exception as e:
        logger.error("Unexpected error sending push: %s", e)
        return False
