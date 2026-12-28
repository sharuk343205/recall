"""
Notification service - push subscription management and sending.
"""
import asyncio
import logging
import asyncpg

from config import settings as app_settings
from core.push import SubscriptionGone, send_push_notification
from models.notification_models import PushSubscription, NotificationSettings

logger = logging.getLogger(__name__)


class NotificationService:
    def __init__(self, db_pool: asyncpg.Pool):
        self.db_pool = db_pool

    async def subscribe(self, subscription: PushSubscription) -> None:
        """Store a push subscription."""
        async with self.db_pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO notification_subscriptions (endpoint, p256dh_key, auth_key)
                VALUES ($1, $2, $3)
                ON CONFLICT (endpoint) DO UPDATE
                SET p256dh_key = EXCLUDED.p256dh_key,
                    auth_key = EXCLUDED.auth_key
                """,
                subscription.endpoint,
                subscription.keys.p256dh,
                subscription.keys.auth,
            )

    async def unsubscribe(self, endpoint: str) -> None:
        """Remove a push subscription."""
        async with self.db_pool.acquire() as conn:
            await conn.execute(
                "DELETE FROM notification_subscriptions WHERE endpoint = $1",
                endpoint,
            )

    async def get_settings(self) -> NotificationSettings | None:
        """Get notification settings (single-user)."""
        async with self.db_pool.acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM notification_settings LIMIT 1")
            if not row:
                return None
            return NotificationSettings(
                enabled=row["enabled"],
                review_reminder_time=row["review_reminder_time"],
                timezone=row["timezone"],
            )

    async def update_settings(self, settings: NotificationSettings) -> None:
        """Update notification settings."""
        async with self.db_pool.acquire() as conn:
            # Check if settings exist
            existing = await conn.fetchrow("SELECT id FROM notification_settings LIMIT 1")
            
            if existing:
                await conn.execute(
                    """
                    UPDATE notification_settings
                    SET enabled = $1,
                        review_reminder_time = $2,
                        timezone = $3,
                        updated_at = NOW()
                    WHERE id = $4
                    """,
                    settings.enabled,
                    settings.review_reminder_time,
                    settings.timezone,
                    existing["id"],
                )
            else:
                await conn.execute(
                    """
                    INSERT INTO notification_settings (enabled, review_reminder_time, timezone)
                    VALUES ($1, $2, $3)
                    """,
                    settings.enabled,
                    settings.review_reminder_time,
                    settings.timezone,
                )

    async def has_active_subscription(self) -> bool:
        """Check if there's at least one subscription."""
        async with self.db_pool.acquire() as conn:
            count = await conn.fetchval(
                "SELECT COUNT(*) FROM notification_subscriptions"
            )
            return count > 0

    async def _send_to_all(self, title: str, body: str, url: str = "/review") -> int:
        """Send to every subscription. Returns how many got it."""
        async with self.db_pool.acquire() as conn:
            rows = await conn.fetch("SELECT * FROM notification_subscriptions")
        sent = 0
        for row in rows:
            info = {
                "endpoint": row["endpoint"],
                "keys": {"p256dh": row["p256dh_key"], "auth": row["auth_key"]},
            }
            try:
                sent += await asyncio.to_thread(send_push_notification, info, title, body, url)
            except SubscriptionGone:
                logger.info("Removing an expired push subscription")
                await self.unsubscribe(row["endpoint"])
        return sent

    async def send_test_notification(self) -> int:
        """Send a test notification to all subscriptions. Returns count sent."""
        return await self._send_to_all("ReCall Test", "Notifications are working.")

    async def send_due_reminder(self) -> int:
        """
        Send today's reminder if it is time: enabled, past the chosen local time, not
        sent yet today, something is due and nothing has been reviewed today.
        Called every minute by the background worker.
        """
        if not (app_settings.VAPID_PRIVATE_KEY and app_settings.VAPID_PUBLIC_KEY):
            return 0
        async with self.db_pool.acquire() as conn:
            # Claiming the day and checking the time happen in one statement, so two
            # workers can never both send.
            claimed = await conn.fetchval(
                """
                UPDATE notification_settings SET last_sent_at = NOW()
                WHERE enabled
                  AND EXISTS (SELECT 1 FROM notification_subscriptions)
                  AND timezone IN (SELECT name FROM pg_timezone_names)
                  AND to_char(NOW() AT TIME ZONE timezone, 'HH24:MI') >= review_reminder_time
                  AND (last_sent_at IS NULL
                       OR (last_sent_at AT TIME ZONE timezone)::date < (NOW() AT TIME ZONE timezone)::date)
                RETURNING timezone
                """
            )
            if not claimed:
                return 0
            due = await conn.fetchval("SELECT COUNT(*) FROM active_questions WHERE due <= NOW()")
            reviewed = await conn.fetchval(
                """
                SELECT EXISTS (SELECT 1 FROM review_logs
                WHERE (reviewed_at AT TIME ZONE $1)::date = (NOW() AT TIME ZONE $1)::date)
                """,
                claimed,
            )
        if not due or reviewed:
            return 0
        cards = f"{due} question{'s are' if due != 1 else ' is'} ready"
        return await self._send_to_all(
            "Five minutes for your memory", f"{cards}. Start today's session.", "/review?daily=1",
        )
