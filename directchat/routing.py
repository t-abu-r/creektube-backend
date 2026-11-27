from django.urls import re_path

from . import consumers
from . import presence

websocket_urlpatterns = [
    re_path(r'^(?:wss?/)?direct-chat/(?P<user2_pk>\d+)/?$', consumers.DirectChatConsumer.as_asgi()),
    re_path(r'^(?:wss?/)?presence/?$', presence.PresenceConsumer.as_asgi()),
    re_path(r'^(?:wss?/)?chat[-_]dock/?$', consumers.DirectChatDockConsumer.as_asgi()),
    re_path(r'^(?:wss?/)?group-chat/(?P<group_pk>\d+)/?$', consumers.GroupChatConsumer.as_asgi()),
]
