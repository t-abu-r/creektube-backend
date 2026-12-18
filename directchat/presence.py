import asyncio
import json
import logging
import os
import uuid
from channels.generic.websocket import AsyncWebsocketConsumer
from channels.db import database_sync_to_async
from django.conf import settings
from .models import OnlineUser

logger = logging.getLogger("directchat.presence")

GROUP_NAME = "presence"
PRESENCE_TTL = 30  # seconds — auto-expires to "offline" without clean disconnect
REFRESH_EVERY = 15  # seconds between TTL refreshes (half of TTL)
PING_INTERVAL = 25
PONG_TIMEOUT = 10

_REDIS_CLIENT = None


def _redis():
    """Return an async Redis client for presence TTLs, or None.

    ``channels_redis`` keeps *host tuples* in ``layer.hosts`` — not connected
    clients — so the previous implementation returned a plain host string and
    every ``.set``/``.delete`` call raised ``AttributeError`` (silently
    swallowed). Connect to ``REDIS_URL`` directly instead, and only when it is
    a genuinely remote instance.
    """
    global _REDIS_CLIENT
    if _REDIS_CLIENT is not None:
        return _REDIS_CLIENT
    url = (os.environ.get("REDIS_URL") or "").strip()
    if not url or any(
        marker in url for marker in ("localhost", "127.0.0.1", "0.0.0.0", "::1")
    ):
        return None
    try:
        import redis.asyncio as aioredis

        _REDIS_CLIENT = aioredis.from_url(url, decode_responses=True)
        return _REDIS_CLIENT
    except Exception:
        return None


class PresenceConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        self.user = self.scope.get("user")
        if not self.user or not self.user.is_authenticated:
            await self.close()
            return

        self._pong_pending = False
        self._ping_task = None
        self._refresh_task = None
        self.share_watching = False
        self.followed_ids = await self.get_followed_user_ids(self.user)
        await self.load_privacy()

        status = await self.get_status(self.user)
        await self.mark_user_status(self.user, status, online=True)
        await self.clear_watching(self.user)
        await self._set_presence_redis(status)

        await self.accept()
        await self.channel_layer.group_add(GROUP_NAME, self.channel_name)
        await self.send_online_users_list()
        await self.broadcast_current()

        try:
            self._ping_task = asyncio.ensure_future(self._ping_loop())
            self._refresh_task = asyncio.ensure_future(self._refresh_loop())
        except Exception:
            logger.exception("Failed to start background tasks for user=%s",
                             self.user.id)

        logger.info("Presence connect user=%s status=%s mode=%s",
                    self.user.id, status, self.presence_mode)

    async def disconnect(self, close_code):
        if self._ping_task:
            self._ping_task.cancel()
            try:
                await self._ping_task
            except asyncio.CancelledError:
                pass
        if self._refresh_task:
            self._refresh_task.cancel()
            try:
                await self._refresh_task
            except asyncio.CancelledError:
                pass

        if getattr(self, "user", None) and self.user.is_authenticated:
            try:
                await self.channel_layer.group_discard(
                    GROUP_NAME, self.channel_name
                )
                await self.mark_user_status(self.user, None, online=False)
                await self.clear_watching(self.user)
                await self.broadcast_current()
                await self._expire_presence_redis()
            except Exception:
                logger.exception("Disconnect cleanup failed user=%s",
                                 self.user.id)

        logger.info("Presence disconnect user=%s code=%s",
                     getattr(self, 'user', None) and self.user.id,
                     close_code)

    async def _ping_loop(self):
        try:
            while True:
                await asyncio.sleep(PING_INTERVAL)
                self._pong_pending = True
                try:
                    await self.send(text_data=json.dumps({
                        "type": "ping",
                        "ts": uuid.uuid4().hex,
                    }))
                except Exception:
                    await self.close(code=4000)
                    return
                await asyncio.sleep(PONG_TIMEOUT)
                if self._pong_pending:
                    logger.warning("Pong timeout user=%s", self.user.id)
                    await self.close(code=4000)
                    return
        except asyncio.CancelledError:
            return

    async def _refresh_loop(self):
        try:
            while True:
                await asyncio.sleep(REFRESH_EVERY)
                status = await self.get_status(self.user)
                await self._set_presence_redis(status)
                self.followed_ids = await self.get_followed_user_ids(self.user)
                await self.load_privacy()
        except asyncio.CancelledError:
            return

    async def receive(self, text_data):
        try:
            data = json.loads(text_data)
        except json.JSONDecodeError:
            return

        if data.get("type") == "pong":
            self._pong_pending = False
            return

        event_type = data.get("type")
        if event_type == "set_privacy":
            await self.load_privacy()
            await self.broadcast_current()
            return

        if event_type == "refresh_follows":
            self.followed_ids = await self.get_followed_user_ids(self.user)
            await self.send_online_users_list()
            return

        if event_type == "set_watching":
            activity = data.get("activity")
            share = bool(data.get("share"))
            await self.save_watching(self.user, activity, share)
            self.share_watching = share
            await self.load_privacy()
            await self.broadcast_current()
            return

        if event_type != "set_status":
            return

        status = data.get("status")
        if status not in {
            OnlineUser.STATUS_ONLINE,
            OnlineUser.STATUS_INVISIBLE,
            OnlineUser.STATUS_DND,
        }:
            return

        await self.mark_user_status(self.user, status, online=True)
        await self._set_presence_redis(status)
        await self.load_privacy()
        await self.broadcast_current()

        await self.send(text_data=json.dumps({
            "type": "presence",
            "user_id": self.user.id,
            "username": self.user.username,
            "status": status,
            "activity": None,
        }))

    async def presence_user(self, event):
        target_id = event["user_id"]
        record = await self.get_online_record_by_id(target_id)
        if record is None:
            payload = {
                "type": "presence",
                "user_id": target_id,
                "username": event.get("username", ""),
                "status": "offline",
                "activity": None,
            }
        else:
            payload = await self.build_presence_payload(
                record,
                is_self=target_id == self.user.id,
                is_follower=target_id in self.followed_ids,
            )
            payload["type"] = "presence"
        await self.send(text_data=json.dumps(payload))

    async def broadcast_current(self):
        await self.channel_layer.group_send(
            GROUP_NAME,
            {
                "type": "presence.user",
                "user_id": self.user.id,
                "username": self.user.username,
            },
        )

    async def send_online_users_list(self):
        online_records = await self.get_online_users()
        for record in online_records:
            payload = await self.build_presence_payload(
                record,
                is_self=record.user_id == self.user.id,
                is_follower=record.user_id in self.followed_ids,
            )
            await self.send(text_data=json.dumps({"type": "presence", **payload}))


            # yo watah the issue some where here

    async def build_presence_payload(
        self, record, is_self=False, is_follower=False
    ):
        if not getattr(record, "is_online", True):
            return {
                "user_id": record.user_id,
                "username": record.user.username,
                "status": "offline",
                "activity": None,
            }

        mode, custom_online, custom_watching = self._privacy_from_record(record)
        activity = None
        if record.watching_title:
            activity = {
                "kind": record.watching_kind,
                "id": record.watching_id,
                "title": record.watching_title,
                "url": record.watching_url,
            }

        override = bool(record.share_watching and activity)
        visible_status = record.status != OnlineUser.STATUS_INVISIBLE
        status_visible = visible_status
        show_activity = True

        if mode == "custom":
            status_visible = visible_status and custom_online
            show_activity = custom_watching

        if override:
            status_visible = True
            show_activity = True

        can_see_activity = is_self or is_follower
        activity_out = (
            activity
            if can_see_activity and show_activity and (visible_status or override)
            else None
        )
        if activity_out:
            status_visible = True

        if is_self:
            status = record.status if visible_status else "offline"
        elif is_follower:
            status = record.status if status_visible else "offline"
        else:
            status = (
                record.status
                if mode == "public" and visible_status and status_visible
                else "offline"
            )
            activity_out = None

        if activity_out and status == OnlineUser.STATUS_INVISIBLE:
            status = OnlineUser.STATUS_ONLINE

        return {
            "user_id": record.user_id,
            "username": record.user.username,
            "status": status,
            "activity": activity_out,
        }

    async def _set_presence_redis(self, status):
        try:
            r = _redis()
            if r is None:
                return
            await r.set(
                f"presence:{self.user.id}",
                json.dumps({
                    "user_id": self.user.id,
                    "username": self.user.username,
                    "status": status,
                }),
                ex=PRESENCE_TTL,
            )
        except Exception:
            logger.debug("Redis presence set failed user=%s", self.user.id)

    async def _expire_presence_redis(self):
        try:
            r = _redis()
            if r is None:
                return
            await r.delete(f"presence:{self.user.id}")
        except Exception:
            logger.debug("Redis presence delete failed user=%s", self.user.id)

    async def load_privacy(self):
        self.presence_mode, self.presence_show_online, self.presence_show_watching = (
            await self.get_privacy(self.user)
        )

    def _privacy_from_record(self, record):
        """Read privacy flags from the already-``select_related`` profile.

        Avoids a ``Profile`` query per online user when building the presence
        list (previously an N+1 on every connect).
        """
        from accounts.models import Profile

        try:
            profile = record.user.profile
        except Exception:
            # Handles missing profile and test doubles without a profile attr.
            return (Profile.PRESENCE_PUBLIC, True, False)
        if profile is None:
            return (Profile.PRESENCE_PUBLIC, True, False)
        return (
            profile.presence_mode,
            profile.presence_show_online,
            profile.presence_show_watching,
        )

    @database_sync_to_async
    def get_privacy(self, user):
        from accounts.models import Profile
        profile, _ = Profile.objects.get_or_create(user_id=user.id)
        return (
            profile.presence_mode,
            profile.presence_show_online,
            profile.presence_show_watching,
        )

    @database_sync_to_async
    def get_followed_user_ids(self, user):
        from media.models import Creek
        return set(
            Creek.objects.filter(author=user)
            .values_list("account__user_id", flat=True)
        )

    @database_sync_to_async
    def get_status(self, user):
        try:
            return OnlineUser.objects.get(user=user).status
        except OnlineUser.DoesNotExist:
            return OnlineUser.STATUS_ONLINE

    @database_sync_to_async
    def get_online_record(self, user):
        return (
            OnlineUser.objects.select_related("user", "user__profile")
            .filter(user=user)
            .first()
        )

    @database_sync_to_async
    def get_online_record_by_id(self, user_id):
        return (
            OnlineUser.objects.select_related("user", "user__profile")
            .filter(user_id=user_id)
            .first()
        )

    @database_sync_to_async
    def get_online_users(self):
        return list(
            OnlineUser.objects.filter(is_online=True)
            .select_related("user", "user__profile")
        )

    @database_sync_to_async
    def mark_user_status(self, user, status, online):
        online_user, _ = OnlineUser.objects.get_or_create(
            user=user,
            defaults={
                "is_online": True,
                "status": status or OnlineUser.STATUS_ONLINE,
            },
        )
        online_user.is_online = online
        if status is not None:
            online_user.status = status
        online_user.save()

    @database_sync_to_async
    def save_watching(self, user, activity, share):
        online_user, _ = OnlineUser.objects.get_or_create(user=user)
        if not activity:
            online_user.watching_kind = ""
            online_user.watching_id = ""
            online_user.watching_title = ""
            online_user.watching_url = ""
            online_user.share_watching = False
        else:
            raw_url = str(activity.get("url") or "")[:512]
            # Only allow http(s) or site-relative URLs. This value is rendered
            # as a link client-side, so ``javascript:``/``data:`` URLs would be
            # a stored-XSS vector.
            safe_url = ""
            if raw_url.startswith(("http://", "https://")) or raw_url.startswith("/"):
                safe_url = raw_url
            online_user.watching_kind = str(activity.get("kind") or "")[:16]
            online_user.watching_id = str(activity.get("id") or "")[:64]
            online_user.watching_title = str(activity.get("title") or "")[:255]
            online_user.watching_url = safe_url
            online_user.share_watching = bool(share)
        online_user.save(update_fields=[
            "watching_kind", "watching_id", "watching_title",
            "watching_url", "share_watching",
        ])

    async def clear_watching(self, user):
        await self.save_watching(user, None, False)
