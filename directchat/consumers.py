import asyncio
import json
import logging
import time
import uuid
from collections import deque

from django.contrib.auth.models import User
from django.db import IntegrityError, models, transaction

from channels.generic.websocket import AsyncWebsocketConsumer
from channels.db import database_sync_to_async

from .models import (
    ChatKeyModel,
    ChatModel,
    GroupChat,
    GroupChatMessage,
    ReceiverModel,
    SenderModel,
)
from .serializers import _user_avatar

logger = logging.getLogger("directchat.consumer")

# WebSocket close codes must be 1000 or 3000-4999.
CLOSE_FORBIDDEN = 4403
CLOSE_NOT_FOUND = 4404
CLOSE_PONG_TIMEOUT = 4000

MAX_MISSED_MESSAGES = 200


class KeepAliveMixin:
    """Shared ping/pong keep-alive plus a simple sliding-window rate limiter."""

    PING_INTERVAL = 25  # seconds between pings
    PONG_TIMEOUT = 10   # seconds to wait for pong before closing
    RATE_LIMIT_COUNT = 10    # max messages...
    RATE_LIMIT_WINDOW = 10   # ...per this many seconds

    # Used in log lines; subclasses may override.
    def _log_label(self):
        return f"user={getattr(getattr(self, 'user', None), 'id', '?')}"

    def _start_keepalive(self):
        self._pong_pending = False
        self._ping_task = None
        self._recent_sends = deque()
        try:
            self._ping_task = asyncio.ensure_future(self._ping_loop())
        except Exception:
            logger.exception("Failed to start ping loop %s", self._log_label())

    async def _stop_keepalive(self):
        task = getattr(self, "_ping_task", None)
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _ping_loop(self):
        try:
            while True:
                await asyncio.sleep(self.PING_INTERVAL)
                self._pong_pending = True
                try:
                    await self.send(text_data=json.dumps({
                        "type": "ping",
                        "ts": uuid.uuid4().hex,
                    }))
                except Exception:
                    logger.debug("Ping send failed %s, closing", self._log_label())
                    await self.close(code=CLOSE_PONG_TIMEOUT)
                    return
                await asyncio.sleep(self.PONG_TIMEOUT)
                if self._pong_pending:
                    logger.warning("Pong timeout %s, closing", self._log_label())
                    await self.close(code=CLOSE_PONG_TIMEOUT)
                    return
        except asyncio.CancelledError:
            return

    def _rate_limited(self):
        """Record a send attempt; return True if the client is over the limit."""
        now = time.monotonic()
        recent = self._recent_sends
        while recent and now - recent[0] > self.RATE_LIMIT_WINDOW:
            recent.popleft()
        if len(recent) >= self.RATE_LIMIT_COUNT:
            return True
        recent.append(now)
        return False

    async def _send_error(self, text):
        await self.send(text_data=json.dumps({"type": "error", "error": text}))


class DirectChatConsumer(KeepAliveMixin, AsyncWebsocketConsumer):
    MAX_MESSAGE_LENGTH = 5000

    def _log_label(self):
        return (f"user={getattr(self, 'user1_username', '?')} "
                f"room={getattr(self, 'room_name', '?')}")

    async def connect(self):
        user1 = self.scope.get("user")
        if not user1 or not user1.is_authenticated:
            await self.close(code=CLOSE_FORBIDDEN)
            return

        user2_pk = self.scope['url_route']['kwargs']['user2_pk']
        user2 = await self.get_usermodel(pk=user2_pk, is_active=True)
        if not user2:
            await self.close(code=CLOSE_NOT_FOUND)
            return

        # Only connected friends (mutual Creeks) may open a DM socket, otherwise
        # any authenticated user could read/write another user's private chat.
        if user2.pk == user1.pk or not await self.are_connected(user1, user2):
            await self.close(code=CLOSE_FORBIDDEN)
            return

        self.user1 = user1
        self.user2 = user2
        self.user1_username = user1.get_username()
        self.user2_username = user2.get_username()

        # Both sender and receiver rows for both users, so queries below use
        # IDs from the correct tables.
        self.user1_sender = await self.get_or_create_sendermodel(user=user1)
        self.user1_receiver = await self.get_or_create_receivermodel(user=user1)
        self.user2_sender = await self.get_or_create_sendermodel(user=user2)
        self.user2_receiver = await self.get_or_create_receivermodel(user=user2)

        # user1 != user2 is guaranteed by the check above.
        usernames = sorted([self.user1_username, self.user2_username])
        chatkey = await self.get_or_create_chatkey(usernames)
        self.room_name = f'direct_chat_room_{chatkey.key}'

        await self.channel_layer.group_add(self.room_name, self.channel_name)
        await self.accept()

        self._start_keepalive()
        logger.info("WS connect user=%s room=%s", user1.id, self.room_name)

    async def disconnect(self, close_code):
        await self._stop_keepalive()

        if hasattr(self, 'room_name'):
            try:
                await self.channel_layer.group_discard(
                    self.room_name, self.channel_name
                )
            except Exception:
                logger.exception("Failed to leave group room=%s user=%s",
                                 self.room_name,
                                 getattr(self, 'user1_username', '?'))

        logger.info("WS disconnect user=%s room=%s code=%s",
                    getattr(self, 'user1_username', '?'),
                    getattr(self, 'room_name', '?'),
                    close_code)

    async def receive(self, text_data):
        try:
            data = json.loads(text_data)
        except (json.JSONDecodeError, TypeError):
            logger.warning("Received invalid JSON from user=%s",
                           getattr(self, "user1_username", "?"))
            return

        if not isinstance(data, dict):
            return

        if data.get("type") == "pong":
            self._pong_pending = False
            return

        # Re-check the friendship on every action (it may have been removed
        # since the socket connected), including history fetches.
        if not await self.are_connected(self.user1, self.user2):
            await self.close(code=CLOSE_FORBIDDEN)
            return

        if data.get("type") == "fetch_missed":
            last_id = data.get("last_message_id")
            if last_id is not None:
                missed = await self._get_messages_after(last_id)
                for msg in missed:
                    await self.send(text_data=json.dumps({
                        "type": "missed_message",
                        "message_id": uuid.uuid4().hex,
                        "chatmodel": msg,
                    }))
            return

        message = data.get("message", "")
        if not isinstance(message, str):
            return
        message = message.strip()
        if not message:
            return
        if len(message) > self.MAX_MESSAGE_LENGTH:
            await self._send_error(
                f"Message is too long (max {self.MAX_MESSAGE_LENGTH} characters)."
            )
            return
        if self._rate_limited():
            await self._send_error("You're sending messages too quickly.")
            return

        chatmodel = await self.create_chatmodel(
            sender=self.user1_sender,
            receiver=self.user2_receiver,
            text=message,
        )

        chatmodel_data = {
            'sender_username': self.user1_username,
            'receiver_username': self.user2_username,
            'text': chatmodel.text,
            'log': f'{chatmodel.log.date()} - {str(chatmodel.log.time())[:8]}',
            'id': chatmodel.id,
            'timestamp': chatmodel.log.isoformat(),
        }

        await self.channel_layer.group_send(
            self.room_name,
            {
                'type': 'send.message',
                'chatmodel': chatmodel_data,
                'message_id': uuid.uuid4().hex,
            }
        )

        # Push a live conversation update to each participant's own per-user
        # group so the sidebar reorders even when the chat window is closed.
        # (viewer, other, incoming, viewer's receiver row, other's sender row)
        updates = (
            (self.user1, self.user2, False,
             self.user1_receiver, self.user2_sender),
            (self.user2, self.user1, True,
             self.user2_receiver, self.user1_sender),
        )
        for viewer, other, incoming, me_receiver, other_sender in updates:
            try:
                payload = await self.build_conversation_update(
                    other, chatmodel, incoming, me_receiver, other_sender
                )
                await self.channel_layer.group_send(
                    f"user_{viewer.id}",
                    {"type": "notify.user", "event": payload},
                )
            except Exception:
                logger.exception("Failed to send conversation update "
                                 "to user=%s", viewer.id)

    async def send_message(self, event):
        await self.send(text_data=json.dumps({
            'chatmodel': event['chatmodel'],
            'message_id': event.get('message_id', uuid.uuid4().hex),
        }))

    @database_sync_to_async
    def build_conversation_update(self, other, chatmodel, incoming,
                                  me_receiver, other_sender):
        unread = ChatModel.objects.filter(
            sender=other_sender,
            receiver=me_receiver,
            is_read=False,
        ).count()
        return {
            "type": "conversation_update",
            "incoming": incoming,
            "conversation": {
                "id": other.id,
                "username": other.username,
                "avatar": _user_avatar(other),
                "last_message": chatmodel.text,
                "last_message_at": chatmodel.log.isoformat(),
                "last_sender_username": self.user1_username,
                "unread": unread > 0,
                "unread_count": unread,
            },
        }

    @database_sync_to_async
    def _get_messages_after(self, after_id):
        try:
            after_id = int(after_id)
        except (TypeError, ValueError):
            return []
        chats = list(
            ChatModel.objects.filter(id__gt=after_id).filter(
                models.Q(sender=self.user1_sender, receiver=self.user2_receiver)
                | models.Q(sender=self.user2_sender, receiver=self.user1_receiver)
            ).select_related("sender__user", "receiver__user")
            .order_by("id")[:MAX_MISSED_MESSAGES]
        )
        return [
            {
                'sender_username': c.sender.user.username,
                'receiver_username': c.receiver.user.username,
                'text': c.text,
                'log': f'{c.log.date()} - {str(c.log.time())[:8]}',
                'id': c.id,
                'timestamp': c.log.isoformat(),
            }
            for c in chats
        ]

    @database_sync_to_async
    def get_usermodel(self, **kwargs):
        try:
            return User.objects.get(**kwargs)
        except User.DoesNotExist:
            return None

    @database_sync_to_async
    def are_connected(self, user_a, user_b):
        """True when both users have Creeked each other (a mutual connection)."""
        from media.models import Creek

        if not Creek.objects.filter(
            author=user_a, account__user_id=user_b.pk
        ).exists():
            return False
        return Creek.objects.filter(
            author=user_b, account__user_id=user_a.pk
        ).exists()

    @database_sync_to_async
    def get_or_create_chatkey(self, usernames):
        """Race-safe once ChatKeyModel.usernames has a unique constraint.

        Without that constraint, IntegrityError is never raised and two
        simultaneous first connections can still create duplicate keys.
        """
        chatkey = ChatKeyModel.get_by_usernames(usernames)
        if chatkey:
            return chatkey
        try:
            with transaction.atomic():
                return ChatKeyModel.objects.create(usernames=usernames)
        except IntegrityError:
            return ChatKeyModel.get_by_usernames(usernames)

    @database_sync_to_async
    def get_or_create_sendermodel(self, **kwargs):
        sender, _ = SenderModel.objects.get_or_create(**kwargs)
        return sender

    @database_sync_to_async
    def get_or_create_receivermodel(self, **kwargs):
        receiver, _ = ReceiverModel.objects.get_or_create(**kwargs)
        return receiver

    @database_sync_to_async
    def get_latest_chatmodel(self, **kwargs):
        return ChatModel.objects.filter(**kwargs).last()

    @database_sync_to_async
    def create_chatmodel(self, **kwargs):
        return ChatModel.objects.create(**kwargs)


# Live Dock Chat messages
class DirectChatDockConsumer(KeepAliveMixin, AsyncWebsocketConsumer):

    def _log_label(self):
        return f"dock user={getattr(getattr(self, 'user1', None), 'id', '?')}"

    async def connect(self):
        user1 = self.scope.get("user")
        if not user1 or not user1.is_authenticated:
            await self.close(code=CLOSE_FORBIDDEN)
            return

        self.user1 = user1
        # NOTE: this room group looks unused by the code shown; remove it if
        # nothing else (e.g. views.py) sends to it.
        self.room_name = f'direct_chat_dock_room_{self.user1.id}'

        await self.channel_layer.group_add(f"user_{self.user1.id}", self.channel_name)
        await self.channel_layer.group_add(self.room_name, self.channel_name)

        await self.accept()
        self._start_keepalive()

    async def disconnect(self, close_code):
        await self._stop_keepalive()

        if hasattr(self, 'user1'):
            for group in (f"user_{self.user1.id}", self.room_name):
                try:
                    await self.channel_layer.group_discard(group, self.channel_name)
                except Exception:
                    logger.exception("Failed to leave group=%s for user=%s",
                                     group, self.user1.id)

    async def receive(self, text_data):
        try:
            data = json.loads(text_data)
        except (json.JSONDecodeError, TypeError):
            logger.warning("Received invalid JSON from user=%s (len=%s)",
                           self.user1.id, len(text_data or ""))
            return

        if not isinstance(data, dict):
            return

        msg_type = data.get("type")

        if msg_type == "pong":
            self._pong_pending = False
            return

        if msg_type != "subscribe_conversations":
            logger.warning("Only subscribe_conversations is allowed for chat "
                           "dock, received %r from user=%s",
                           str(msg_type)[:50], self.user1.id)
            return

        unread = await self._get_unread_conversations()
        for entry in unread:
            await self.send(text_data=json.dumps({
                "type": "chat_update",
                "other_user_id": entry["other_user_id"],
                "unread": True,
                "unread_count": entry["unread_count"],
            }))

    # --- handler for group_send pushes from DirectChatConsumer ---
    async def notify_user(self, event):
        await self.send(text_data=json.dumps(event["event"]))

    @database_sync_to_async
    def _get_unread_conversations(self):
        me_receiver = ReceiverModel.objects.filter(user=self.user1).first()
        if not me_receiver:
            return []
        unread_qs = (
            ChatModel.objects
            .filter(receiver=me_receiver, is_read=False)
            .values("sender__user_id")
            .annotate(unread_count=models.Count("id"))
        )
        return [
            {"other_user_id": row["sender__user_id"],
             "unread_count": row["unread_count"]}
            for row in unread_qs
        ]


class GroupChatConsumer(KeepAliveMixin, AsyncWebsocketConsumer):
    """Live group messaging. Membership is checked on connect and on send."""

    MAX_MESSAGE_LENGTH = 5000

    def _log_label(self):
        return (f"group={getattr(self, 'group_pk', '?')} "
                f"user={getattr(getattr(self, 'user', None), 'id', '?')}")

    async def connect(self):
        user = self.scope.get("user")
        if not user or not user.is_authenticated:
            await self.close(code=CLOSE_FORBIDDEN)
            return

        group_pk = self.scope['url_route']['kwargs']['group_pk']
        group = await self.get_group(user, group_pk)
        if not group:
            await self.close(code=CLOSE_NOT_FOUND)
            return

        self.user = user
        self.group = group
        self.group_pk = group.pk
        self.room_name = f'group_chat_room_{self.group_pk}'

        await self.channel_layer.group_add(self.room_name, self.channel_name)
        await self.accept()

        self._start_keepalive()
        logger.info("WS group connect user=%s group=%s", user.id, self.group_pk)

    async def disconnect(self, close_code):
        await self._stop_keepalive()

        if hasattr(self, 'room_name'):
            try:
                await self.channel_layer.group_discard(
                    self.room_name, self.channel_name
                )
            except Exception:
                logger.exception("Failed to leave group room=%s user=%s",
                                 self.room_name,
                                 getattr(getattr(self, 'user', None), 'id', '?'))

        logger.info("WS group disconnect user=%s room=%s code=%s",
                    getattr(getattr(self, 'user', None), 'id', '?'),
                    getattr(self, 'room_name', '?'),
                    close_code)

    async def receive(self, text_data):
        try:
            data = json.loads(text_data)
        except (json.JSONDecodeError, TypeError):
            return

        if not isinstance(data, dict):
            return

        if data.get("type") == "pong":
            self._pong_pending = False
            return

        if not await self.is_member():
            await self.close(code=CLOSE_FORBIDDEN)
            return

        if data.get("type") == "fetch_missed":
            last_id = data.get("last_message_id")
            if last_id is not None:
                missed = await self.get_messages_after(last_id)
                for msg in missed:
                    await self.send(text_data=json.dumps({
                        "type": "missed_group_message",
                        "groupmodel": msg,
                        "message_id": uuid.uuid4().hex,
                    }))
            return

        raw = data.get("message")
        if not isinstance(raw, str):
            return
        text = raw.strip()
        if not text:
            return
        if len(text) > self.MAX_MESSAGE_LENGTH:
            await self._send_error(
                f"Message is too long (max {self.MAX_MESSAGE_LENGTH} characters)."
            )
            return
        if self._rate_limited():
            await self._send_error("You're sending messages too quickly.")
            return

        message = await self.create_message(self.user, text)
        groupmodel = {
            'id': message.id,
            'group_chat': self.group_pk,
            'sender_username': self.user.username,
            'text': message.text,
            'timestamp': message.timestamp.isoformat(),
        }
        await self.channel_layer.group_send(
            self.room_name,
            {
                'type': 'send.group_message',
                'groupmodel': groupmodel,
                'message_id': uuid.uuid4().hex,
            },
        )

        # Refresh every member's sidebar preview without making them refetch.
        from .views import _broadcast_group
        await database_sync_to_async(_broadcast_group)(self.group)

    async def send_group_message(self, event):
        await self.send(text_data=json.dumps({
            'type': 'group_message',
            'groupmodel': event['groupmodel'],
            'message_id': event.get('message_id', uuid.uuid4().hex),
        }))

    @database_sync_to_async
    def get_group(self, user, group_pk):
        return GroupChat.objects.filter(pk=group_pk, members=user).distinct().first()

    @database_sync_to_async
    def is_member(self):
        return self.group.members.filter(pk=self.user.pk).exists()

    @database_sync_to_async
    def create_message(self, user, text):
        return GroupChatMessage.objects.create(
            group_chat=self.group,
            sender=user,
            text=text,
        )

    @database_sync_to_async
    def get_messages_after(self, after_id):
        try:
            after_id = int(after_id)
        except (TypeError, ValueError):
            return []
        messages = GroupChatMessage.objects.filter(
            group_chat=self.group,
            id__gt=after_id,
        ).select_related("sender").order_by("id")[:MAX_MISSED_MESSAGES]
        return [
            {
                'id': message.id,
                'group_chat': self.group_pk,
                'sender_username': message.sender.username,
                'text': message.text,
                'timestamp': message.timestamp.isoformat(),
            }
            for message in messages
        ]