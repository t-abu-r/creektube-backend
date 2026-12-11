from django.urls import path

from . import views

app_name = 'directchat'

urlpatterns = [
    # API endpoints for Next.js
    path('api/users/', views.UserListView.as_view(), name='api-user-list'),
    path('api/conversations/', views.ConversationsView.as_view(), name='api-conversations'),
    path('api/send/', views.SendMessageView.as_view(), name='api-send'),
    path('api/chat/send/', views.SendMessageView.as_view(), name='api-chat-send'),
    path('api/chat/<int:user2_pk>/history/', views.ChatHistoryView.as_view(), name='api-chat-history'),
    path('api/chat/<int:user2_pk>/read/', views.MarkChatReadView.as_view(), name='api-chat-read'),
    path('api/groups/', views.GroupListView.as_view(), name='api-group-list'),
    path('api/groups/<int:group_pk>/', views.GroupDetailView.as_view(), name='api-group-detail'),
    path('api/groups/<int:group_pk>/members/', views.GroupMembersView.as_view(), name='api-group-members'),
]
