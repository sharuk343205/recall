"""
Push notification support using Web Push API with VAPID keys.
VAPID keys MUST be configured via environment variables for security.
"""
import json
import logging
from pywebpush import webpush, WebPushException

from config import settings

logger = logging.getLogger(__name__)


def ensure_vapid_keys() -> tuple[str, str]:
    private_key = settings.VAPID_PRIVATE_KEY
    public_key = settings.VAPID_PUBLIC_KEY
    
    if not private_key or not public_key:
        raise ValueError("VAPID keys not configured. Set VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY in environment.")
    
    return private_key, public_key


class SubscriptionGone(Exception):
    """The browser dropped this subscription; it will never work again."""


def _subject() -> str:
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
