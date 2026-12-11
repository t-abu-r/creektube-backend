import uuid

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Count, Q
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import IsAuthenticated

from media.models import Creek

from .models import SenderModel, ReceiverModel, ChatModel, ChatKeyModel, GroupChat
from .serializers import (
    GroupChatMessageSerializer,
    UserSerializer,
    _user_avatar,
)


def _connected_users_ids(user):
    """User ids with whom ``user`` has a mutual Creek (a "connection")."""
    my_creeked_ids = set(
        Creek.objects.filter(author=user)
        .values_list('account__user_id', flat=True)
    )
    creeked_me_ids = set(
        Creek.objects.filter(account__user=user)
        .values_list('author_id', flat=True)
    )
    return my_creeked_ids & creeked_me_ids


def _conversation_update(viewer, other, chat, incoming, sender_username):
    me_sender, _ = SenderModel.objects.get_or_create(user=viewer)
    me_receiver, _ = ReceiverModel.objects.get_or_create(user=viewer)
    other_sender, _ = SenderModel.objects.get_or_create(user=other)
    unread = ChatModel.objects.filter(
        sender=other_sender, receiver=me_receiver, is_read=False,
    ).count()
    return {
        "type": "conversation_update",
        "incoming": incoming,
        "conversation": {
            "id": other.id,
            "username": other.username,
            "avatar": _user_avatar(other),
            "last_message": chat.text,
            "last_message_at": chat.log.isoformat(),
            "last_sender_username": sender_username,
            "unread": unread > 0,
            "unread_count": unread,
        },
    }


def _group_summary(group):
    """Shape used by both the REST API and websocket group updates."""
    members = list(group.members.all())
    last = group.messages.select_related("sender").order_by("-timestamp", "-id").first()
    return {
        "id": group.id,
        "name": group.name,
        "created_by": group.created_by.username if group.created_by_id else None,
        "created_at": group.created_at.isoformat() if group.created_at else None,
        "member_count": len(members),
        "members": [
            {
                "id": user.id,
                "username": user.username,
                "avatar": _user_avatar(user),
            }
            for user in members
        ],
        "last_message": last.text if last else None,
        "last_message_at": last.timestamp.isoformat() if last else None,
        "last_sender_username": last.sender.username if last else None,
        "unread": False,
        "unread_count": 0,
    }


def _broadcast_group(group, event_type="group_update"):
    """Push a refreshed group summary to every member's chat-dock socket."""
    try:
        layer = get_channel_layer()
        if layer is None:
            return
        event = {
            "type": "notify.user",
            "event": {"type": event_type, "group": _group_summary(group)},
        }
        for user_id in group.members.values_list("id", flat=True):
            async_to_sync(layer.group_send)(f"user_{user_id}", event)
    except Exception:
        # Group messaging must still work when no channel layer is reachable.
        pass


def _get_user_group(user, group_pk):
    return GroupChat.objects.filter(pk=group_pk, members=user).distinct().first()


def _parse_user_id(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class UserListView(APIView):
    """API endpoint to list connected users for direct chat.

    Two users are "connected" when they have mutually Creeked each
    other — both have created a Creek pointing at the other user's
    MediaProfile.  Only connected users appear in this list.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        connected_ids = _connected_users_ids(request.user)

        users_list = (
            User.objects.filter(id__in=connected_ids, is_active=True)
            .exclude(username="youtube_system")
            .order_by("username")
        )

        serializer = UserSerializer(users_list, many=True)

        return Response(serializer.data)


class ConversationsView(APIView):
    """Recent conversations for the current user's chat sidebar.

    Returns connected users with their last message preview and unread
    status, ordered most-recently-active first.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        connected_ids = _connected_users_ids(request.user)
        users = (
            User.objects.filter(id__in=connected_ids, is_active=True)
            .exclude(username="youtube_system")
        )

        me_sender, _ = SenderModel.objects.get_or_create(user=request.user)
        me_receiver, _ = ReceiverModel.objects.get_or_create(user=request.user)

        # Unread counts keyed by "other user's sender" id
        unread_map = {
            row["sender_id"]: row["count"]
            for row in ChatModel.objects.filter(
                receiver=me_receiver, is_read=False,
            )
            .values("sender_id")
            .annotate(count=Count("id"))
        }

        conversations = []
        for other in users:
            other_sender, _ = SenderModel.objects.get_or_create(user=other)
            other_receiver, _ = ReceiverModel.objects.get_or_create(user=other)

            last = (
                ChatModel.objects.filter(
                    Q(sender=me_sender, receiver=other_receiver)
                    | Q(sender=other_sender, receiver=me_receiver)
                )
                .select_related("sender__user")
                .order_by("-log")
                .first()
            )

            conversations.append({
                "id": other.id,
                "username": other.username,
                "avatar": _user_avatar(other),
                "last_message": last.text if last else None,
                "last_message_at": last.log.isoformat() if last else None,
                "last_sender_username": (
                    last.sender.user.username if last else None
                ),
                "unread": unread_map.get(other_sender.id, 0) > 0,
                "unread_count": unread_map.get(other_sender.id, 0),
            })

        conversations.sort(
            key=lambda c: c["last_message_at"] or "",
            reverse=True,
        )

        return Response(conversations)


class SendMessageView(APIView):
    """Send a direct message to a connected Kreektube friend."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        user_id = _parse_user_id(request.data.get("user_id"))
        text = str(request.data.get("message") or "").strip()
        if not user_id or not text:
            return Response(
                {"error": "user_id and message are required"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if user_id == request.user.id:
            return Response(
                {"error": "You cannot message yourself"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if len(text) > 5000:
            return Response(
                {"error": "Message is too long (max 5000 characters)"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        recipient = User.objects.filter(
            pk=user_id, is_active=True,
        ).exclude(username="youtube_system").first()
        if not recipient:
            return Response(
                {"error": "User not found"},
                status=status.HTTP_404_NOT_FOUND,
            )
        if user_id not in _connected_users_ids(request.user):
            return Response(
                {"error": "You can only send to your connected Kreektube friends"},
                status=status.HTTP_403_FORBIDDEN,
            )

        me_sender, _ = SenderModel.objects.get_or_create(user=request.user)
        other_receiver, _ = ReceiverModel.objects.get_or_create(user=recipient)
        chat = ChatModel.objects.create(
            sender=me_sender, receiver=other_receiver, text=text,
        )

        chatmodel_data = {
            "id": chat.id,
            "sender_username": request.user.get_username(),
            "receiver_username": recipient.get_username(),
            "text": chat.text,
            "log": f"{chat.log.date()} - {str(chat.log.time())[:8]}",
            "timestamp": chat.log.isoformat(),
        }
        message_id = uuid.uuid4().hex

        try:
            layer = get_channel_layer()
            if layer is not None:
                usernames = sorted([
                    request.user.get_username(),
                    recipient.get_username(),
                ])
                chatkey, _ = ChatKeyModel.objects.get_or_create(
                    pair_key=ChatKeyModel.make_pair_key(usernames),
                    defaults={"usernames": usernames},
                )
                async_to_sync(layer.group_send)(
                    f"direct_chat_room_{chatkey.key}",
                    {
                        "type": "send.message",
                        "chatmodel": chatmodel_data,
                        "message_id": message_id,
                    },
                )
                for viewer, other, incoming in (
                    (request.user, recipient, False),
                    (recipient, request.user, True),
                ):
                    async_to_sync(layer.group_send)(
                        f"user_{viewer.id}",
                        {
                            "type": "notify.user",
                            "event": _conversation_update(
                                viewer,
                                other,
                                chat,
                                incoming,
                                request.user.get_username(),
                            ),
                        },
                    )
        except Exception:
            pass

        return Response(
            {
                "id": chat.id,
                "text": chat.text,
                "timestamp": chat.log.isoformat(),
                "other_user": {
                    "id": recipient.id,
                    "username": recipient.username,
                },
            },
            status=status.HTTP_201_CREATED,
        )


class ChatHistoryView(APIView):
    """API endpoint to get chat history between current user and another user."""
    permission_classes = [IsAuthenticated]

    def get(self, request, user2_pk):
        try:
            user1 = request.user
            user2 = User.objects.get(pk=user2_pk, is_active=True)
        except User.DoesNotExist:
            return Response(
                {"error": "User not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        # Authorisation: only mutual connections may read (and mark read) a DM
        # thread. Without this any authenticated user could enumerate user IDs
        # and read other people's private messages.
        if user2.pk == user1.pk or user2.pk not in _connected_users_ids(user1):
            return Response(
                {"error": "You are not connected with this user"},
                status=status.HTTP_403_FORBIDDEN,
            )

        # Setup sender and receiver models (create if missing)
        user1_sender, _ = SenderModel.objects.get_or_create(user=user1)
        user2_sender, _ = SenderModel.objects.get_or_create(user=user2)
        user1_receiver, _ = ReceiverModel.objects.get_or_create(user=user1)
        user2_receiver, _ = ReceiverModel.objects.get_or_create(user=user2)

        # Mark messages received from user2 as read
        ChatModel.objects.filter(
            sender=user2_sender, receiver=user1_receiver, is_read=False,
        ).update(is_read=True)

        # Get chats between both users
        user1_chats = ChatModel.objects.filter(sender=user1_sender, receiver=user2_receiver)
        user2_chats = ChatModel.objects.filter(sender=user2_sender, receiver=user1_receiver)

        # Combine and sort chats
        chats = list(user1_chats) + list(user2_chats)
        if user1.username != user2.username:
            chats.sort(key=lambda x: x.pk)

        # Serialize the chat history
        messages = []
        for chat in chats:
            messages.append({
                "id": chat.id,
                "sender_username": chat.sender.user.username,
                "receiver_username": chat.receiver.user.username,
                "text": chat.text,
                "timestamp": chat.log.isoformat(),
            })

        other_user = User.objects.get(pk=user2_pk)
        avatar_url = _user_avatar(other_user)

        return Response({
            "other_user": {
                "id": user2.id,
                "username": user2.username,
                "avatar": avatar_url,
            },
            "messages": messages
        })


class MarkChatReadView(APIView):
    """Mark every message from ``user2_pk`` as read for the current user."""

    permission_classes = [IsAuthenticated]

    def post(self, request, user2_pk):
        try:
            user2 = User.objects.get(pk=user2_pk, is_active=True)
        except User.DoesNotExist:
            return Response(
                {"error": "User not found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        if user2.pk == request.user.pk or user2.pk not in _connected_users_ids(request.user):
            return Response(
                {"error": "You are not connected with this user"},
                status=status.HTTP_403_FORBIDDEN,
            )

        user2_sender, _ = SenderModel.objects.get_or_create(user=user2)
        user1_receiver, _ = ReceiverModel.objects.get_or_create(user=request.user)
        ChatModel.objects.filter(
            sender=user2_sender,
            receiver=user1_receiver,
            is_read=False,
        ).update(is_read=True)
        return Response({"status": "ok"})


class GroupListView(APIView):
    """List the current user's groups and create new ones."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        groups = GroupChat.objects.filter(members=request.user).distinct()
        summaries = [_group_summary(group) for group in groups]
        summaries.sort(key=lambda g: g["last_message_at"] or g.get("created_at") or "", reverse=True)
        return Response(summaries)

    def post(self, request):
        name = str(request.data.get("name") or "").strip()
        if not name:
            return Response({"error": "Group name is required."}, status=status.HTTP_400_BAD_REQUEST)

        raw_ids = request.data.get("member_ids") or []
        if not isinstance(raw_ids, list):
            return Response(
                {"error": "member_ids must be a list of user ids."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        member_ids = set()
        for value in raw_ids:
            parsed = _parse_user_id(value)
            if parsed is None:
                return Response(
                    {"error": "Invalid user id in member_ids."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            member_ids.add(parsed)
        member_ids.discard(request.user.id)

        if not member_ids:
            return Response(
                {"error": "Add at least one other person to start a group."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        connected_ids = _connected_users_ids(request.user)
        invalid = member_ids - connected_ids
        if invalid:
            return Response(
                {"error": "Only people you are connected with can be added to a group."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            group = GroupChat.objects.create(name=name[:255], created_by=request.user)
            group.members.add(request.user, *User.objects.filter(id__in=member_ids))
            summary = _group_summary(group)

        _broadcast_group(group)
        return Response(summary, status=status.HTTP_201_CREATED)


class GroupDetailView(APIView):
    """Group info, recent history, rename, and leave."""

    permission_classes = [IsAuthenticated]

    def get(self, request, group_pk):
        group = _get_user_group(request.user, group_pk)
        if not group:
            return Response({"error": "Group not found."}, status=status.HTTP_404_NOT_FOUND)

        payload = _group_summary(group)
        messages = list(
            group.messages.select_related("sender").order_by("-timestamp", "-id")[:100]
        )
        messages.reverse()
        payload["messages"] = GroupChatMessageSerializer(messages, many=True).data
        return Response(payload)

    def patch(self, request, group_pk):
        group = _get_user_group(request.user, group_pk)
        if not group:
            return Response({"error": "Group not found."}, status=status.HTTP_404_NOT_FOUND)
        if group.created_by_id != request.user.id:
            return Response(
                {"error": "Only the group creator can rename it."},
                status=status.HTTP_403_FORBIDDEN,
            )

        name = str(request.data.get("name") or "").strip()
        if not name:
            return Response({"error": "Group name is required."}, status=status.HTTP_400_BAD_REQUEST)

        group.name = name[:255]
        group.save(update_fields=["name"])
        _broadcast_group(group)
        return Response(_group_summary(group))

    def delete(self, request, group_pk):
        group = _get_user_group(request.user, group_pk)
        if not group:
            return Response({"error": "Group not found."}, status=status.HTTP_404_NOT_FOUND)

        remaining = list(group.members.exclude(id=request.user.id))
        with transaction.atomic():
            if not remaining:
                group.delete()
                return Response({"detail": "Group deleted."})
            group.members.remove(request.user)
            if group.created_by_id == request.user.id:
                group.created_by = remaining[0]
                group.save(update_fields=["created_by"])

        _broadcast_group(group)
        return Response({"detail": "Left group."})


class GroupMembersView(APIView):
    """Add or remove group members."""

    permission_classes = [IsAuthenticated]

    def post(self, request, group_pk):
        group = _get_user_group(request.user, group_pk)
        if not group:
            return Response({"error": "Group not found."}, status=status.HTTP_404_NOT_FOUND)

        user_id = _parse_user_id(request.data.get("user_id"))
        if user_id is None:
            return Response({"error": "user_id is required."}, status=status.HTTP_400_BAD_REQUEST)
        if user_id == request.user.id or group.members.filter(id=user_id).exists():
            return Response({"error": "That person is already in the group."}, status=status.HTTP_400_BAD_REQUEST)
        if user_id not in _connected_users_ids(request.user):
            return Response(
                {"error": "Only people you are connected with can be added."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        group.members.add(user_id)
        _broadcast_group(group)
        return Response(_group_summary(group), status=status.HTTP_201_CREATED)

    def delete(self, request, group_pk):
        group = _get_user_group(request.user, group_pk)
        if not group:
            return Response({"error": "Group not found."}, status=status.HTTP_404_NOT_FOUND)

        user_id = _parse_user_id(request.data.get("user_id") or request.query_params.get("user_id"))
        if user_id is None or not group.members.filter(id=user_id).exists():
            return Response({"error": "That person is not in the group."}, status=status.HTTP_400_BAD_REQUEST)
        if user_id != request.user.id and group.created_by_id != request.user.id:
            return Response(
                {"error": "Only the group creator can remove other members."},
                status=status.HTTP_403_FORBIDDEN,
            )
        if group.members.count() <= 1:
            return Response({"error": "A group needs at least one member."}, status=status.HTTP_400_BAD_REQUEST)

        group.members.remove(user_id)
        if group.created_by_id == user_id:
            group.created_by = group.members.first()
            group.save(update_fields=["created_by"])
        _broadcast_group(group)
        return Response(_group_summary(group))

