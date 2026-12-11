from rest_framework import serializers
from accounts.models import Profile
import os
from .models import *
from .tags import tag_names_for
from .youtube import YOUTUBE_SYSTEM_USERNAME


def _media_url(request, file_field):
    """Build an absolute URL for an ``ImageField``/``FileField`` safely.

    Handles already-absolute CDN URLs (Cloudinary) without double-prefixing
    and returns ``None`` when the value is empty or has no backing file.
    """
    if not file_field:
        return None
    try:
        url = file_field.url
    except (ValueError, AttributeError):
        return None
    if url.startswith(("http://", "https://")):
        return url
    return request.build_absolute_uri(url) if request else url


class MediaProfileSerializer(serializers.ModelSerializer):
    username = serializers.CharField(source='user.username', read_only=True)
    avatar = serializers.SerializerMethodField()
    banner = serializers.SerializerMethodField()
    active = serializers.BooleanField(source='user.is_active', read_only=True)
    titles = serializers.SerializerMethodField()

    class Meta:
        model = MediaProfile
        fields = ["id", "username", "categories", "moderator", "official", "active", "avatar", "banner", "titles"]

    def get_titles(self, obj):
        return obj.title_payloads()

    def get_thumbnail(self, obj):
        request = self.context.get("request")
        profile = getattr(obj.user, "profile", None)
        if profile and profile.avatar:
            return _media_url(request, profile.avatar)
        return None

    def get_avatar(self, obj):
        request = self.context.get("request")
        profile = getattr(obj.user, "profile", None)
        if profile and profile.avatar:
            return _media_url(request, profile.avatar)
        return None

    def get_banner(self, obj):
        if not obj.banner:
            return None
        request = self.context.get("request")
        return _media_url(request, obj.banner)


class CategoryVideoSerializer(serializers.ModelSerializer):
    video_count = serializers.IntegerField(read_only=True)
    count_videos = serializers.SerializerMethodField()

    class Meta:
        model = CategoryVideo
        fields = ["id", "name", "slug", "video_count", "count_videos"]

    def get_count_videos(self, obj):
        return obj.count_videos


class LikeSerializer(serializers.ModelSerializer):
    author = serializers.CharField(source="author.username", read_only=True)

    class Meta:
        model = Like
        fields = ["id", "author", "video", "created_at"]


class DisPikeSerializer(serializers.ModelSerializer):
    author = serializers.CharField(source="author.username", read_only=True)

    class Meta:
        model = DisPike
        fields = ["id", "author", "video", "created_at"]


class CreekSerializer(serializers.ModelSerializer):
    author = serializers.CharField(source="author.username", read_only=True)

    class Meta:
        model = Creek
        fields = ["id", "author", "account", "created_at"]


class CommentSerializer(serializers.ModelSerializer):
    author = serializers.CharField(source="author.username", read_only=True)
    author_id = serializers.SerializerMethodField()
    author_avatar = serializers.SerializerMethodField()
    is_pinned = serializers.BooleanField(read_only=True)
    replies = serializers.SerializerMethodField()
    edited = serializers.BooleanField(read_only=True)
    likes_count = serializers.SerializerMethodField()
    is_liked = serializers.SerializerMethodField()
    source = serializers.SerializerMethodField()
    read_only = serializers.SerializerMethodField()

    class Meta:
        model = Comment
        fields = ["id", "author", "author_id", "author_avatar", "text", "timestamp",
                  "updated_at", "is_pinned", "edited", "parent", "replies",
                  "likes_count", "is_liked", "source", "read_only"]

    def get_source(self, obj):
        return "kreektube"

    def get_read_only(self, obj):
        return False

    def get_author_id(self, obj):
        media_profile = getattr(obj.author, "mediaprofile", None)
        return media_profile.id if media_profile else None

    def get_author_avatar(self, obj):
        request = self.context.get("request")
        profile = getattr(obj.author, "profile", None)
        if profile and profile.avatar:
            return _media_url(request, profile.avatar)
        return None

    def get_replies(self, obj):
        if obj.parent is not None:
            return []
        replies = obj.replies.filter(author__is_active=True).order_by('timestamp')
        return CommentSerializer(replies, many=True, context=self.context).data

    def get_likes_count(self, obj):
        return obj.likes.count()

    def get_is_liked(self, obj):
        request = self.context.get("request")
        if request and request.user.is_authenticated:
            return obj.likes.filter(author=request.user).exists()
        return False


class SnipSerializer(serializers.ModelSerializer):
    author = serializers.CharField(source="author.username", read_only=True)
    author_id = serializers.SerializerMethodField()
    author_user_id = serializers.IntegerField(source="author_id", read_only=True)
    author_avatar = serializers.SerializerMethodField()
    author_active = serializers.SerializerMethodField()
    video = serializers.SerializerMethodField()
    thumbnail = serializers.SerializerMethodField()
    is_liked = serializers.SerializerMethodField()
    is_saved = serializers.SerializerMethodField()
    is_disliked = serializers.SerializerMethodField()
    source_type = serializers.SerializerMethodField()
    content_type = serializers.SerializerMethodField()
    duration = serializers.IntegerField(read_only=True)
    tags = serializers.SerializerMethodField()
    category = serializers.SerializerMethodField()
    category_name = serializers.SerializerMethodField()
    comment_count = serializers.SerializerMethodField()
    creator_followers = serializers.SerializerMethodField()
    is_followed = serializers.SerializerMethodField()
    creator_verified = serializers.SerializerMethodField()
    reason = serializers.SerializerMethodField()

    class Meta:
        model = Snip
        fields = [
            "id", "title", "description", "video", "thumbnail", "visibility", "timestamp",
            "is_approved", "author", "author_id", "author_user_id", "author_avatar", "author_active",
            "view_count", "like_count", "dislike_count", "is_liked", "is_saved", "is_disliked",
            "source_type", "content_type", "duration", "tags", "category", "category_name",
            "comment_count", "creator_followers", "is_followed", "creator_verified", "reason",
        ]

    def _state_lookup(self, obj, key):
        """Batched lookup state (liked/saved/disliked ids) passed via context."""
        state = self.context.get(key)
        if isinstance(state, dict):
            return state.get(obj.id)
        if isinstance(state, (set, list)):
            return obj.id in state
        return None

    def get_tags(self, obj):
        return tag_names_for(obj)

    def get_author_active(self, obj):
        return obj.author.is_active

    def get_author_id(self, obj):
        profile = getattr(obj.author, "mediaprofile", None)
        return profile.pk if profile else obj.author.id

    def get_video(self, obj):
        if not obj.video:
            return None
        return obj.video

    def get_thumbnail(self, obj):
        if not obj.thumbnail:
            return None
        return obj.thumbnail

    def get_author_avatar(self, obj):
        profile = getattr(obj.author, "profile", None)
        if profile and profile.avatar:
            return _media_url(self.context.get("request"), profile.avatar)
        return None

    def get_is_liked(self, obj):
        known = self._state_lookup(obj, "snip_liked_ids")
        if known is not None:
            return bool(known)
        request = self.context.get("request")
        if request and request.user.is_authenticated:
            return obj.likes.filter(author=request.user).exists()
        return False

    def get_is_saved(self, obj):
        known = self._state_lookup(obj, "snip_saved_ids")
        if known is not None:
            return bool(known)
        request = self.context.get("request")
        if request and request.user.is_authenticated:
            return obj.saves.filter(author=request.user).exists()
        return False

    def get_is_disliked(self, obj):
        known = self._state_lookup(obj, "snip_disliked_ids")
        if known is not None:
            return bool(known)
        request = self.context.get("request")
        if request and request.user.is_authenticated:
            return obj.dislikes.filter(author=request.user).exists()
        return False

    def get_category(self, obj):
        return obj.category.slug if obj.category else None

    def get_category_name(self, obj):
        return obj.category.name if obj.category else None

    def get_comment_count(self, obj):
        if hasattr(obj, "comment_count") and obj.comment_count is not None:
            return obj.comment_count
        return obj.comments.count()

    def get_creator_followers(self, obj):
        if hasattr(obj, "creator_followers") and obj.creator_followers is not None:
            return obj.creator_followers
        batched = self.context.get("snip_creator_followers")
        if isinstance(batched, dict):
            return batched.get(obj.author_id, 0)
        try:
            return obj.author.mediaprofile.account.count() if getattr(obj.author, "mediaprofile", None) else 0
        except Exception:
            return 0

    def get_is_followed(self, obj):
        request = self.context.get("request")
        if request and request.user.is_authenticated:
            batched = self.context.get("snip_followed_author_ids")
            if isinstance(batched, set):
                return obj.author_id in batched
            profile = getattr(obj.author, "mediaprofile", None)
            if profile:
                from .models import Creek
                return Creek.objects.filter(author=request.user, account=profile).exists()
        return False

    def get_creator_verified(self, obj):
        profile = getattr(obj.author, "mediaprofile", None)
        if profile is None:
            return False
        return profile.is_moderator() or profile.is_official()

    def get_reason(self, obj):
        reasons = self.context.get("snip_reasons")
        if isinstance(reasons, dict):
            return reasons.get(obj.id)
        return None

    def get_source_type(self, obj):
        return "KREEKTUBE"

    def get_content_type(self, obj):
        return "SNIP"


class VideoSerializer(serializers.ModelSerializer):
    id = serializers.SerializerMethodField()
    author = serializers.SerializerMethodField()
    author_avatar = serializers.SerializerMethodField()
    author_active = serializers.SerializerMethodField()
    thumbnail = serializers.SerializerMethodField()
    video = serializers.SerializerMethodField()
    comments = serializers.SerializerMethodField()
    category = serializers.SlugRelatedField(slug_field="slug", read_only=True)
    category_name = serializers.SerializerMethodField()
    author_id = serializers.SerializerMethodField()
    view_count = serializers.IntegerField(read_only=True)
    source_type = serializers.CharField(read_only=True)
    youtube_video_id = serializers.CharField(read_only=True)
    youtube_channel_id = serializers.CharField(read_only=True)
    youtube_channel_name = serializers.CharField(read_only=True)
    embed_url = serializers.SerializerMethodField()
    content_type = serializers.CharField(read_only=True)
    duration = serializers.IntegerField(read_only=True)
    tags = serializers.SerializerMethodField()

    class Meta:
        model = Video
        fields = [
            "id", "category", "category_name", "title", "description", "thumbnail", "video", "visibility",
            "timestamp", "is_approved", "author", "author_id", "author_avatar", "author_active",
            "comments", "view_count", "source_type", "youtube_video_id", "youtube_channel_id",
            "youtube_channel_name", "embed_url", "content_type", "duration", "tags",
        ]

    def get_tags(self, obj):
        return tag_names_for(obj)

    def get_author_active(self, obj):
        return obj.author.is_active

    def get_id(self, obj):
        # Auto-materialized YouTube rows (owned by the reserved system account)
        # are addressed by their YouTube ID so every link behaves exactly like
        # the live feed item. Creator-added YouTube videos keep their real id.
        if (
            obj.source_type == "YOUTUBE"
            and obj.youtube_video_id
            and obj.author.username == YOUTUBE_SYSTEM_USERNAME
        ):
            return obj.youtube_video_id
        return obj.pk

    def get_author(self, obj):
        # Materialized YouTube rows are owned by the system account for
        # bookkeeping; show the real YouTube channel name instead.
        if (
            obj.source_type == "YOUTUBE"
            and obj.author.username == YOUTUBE_SYSTEM_USERNAME
        ):
            return obj.youtube_channel_name or "YouTube"
        return obj.author.username

    def get_category_name(self, obj):
        if obj.category:
            return obj.category.name
        return None

    def get_comments(self, obj):
        comments = obj.comments.filter(parent=None, author__is_active=True).order_by('-is_pinned', '-timestamp')
        return CommentSerializer(comments, many=True, context=self.context).data

    def get_author_id(self, obj):
        if obj.source_type == "YOUTUBE":
            return None
        media_profile = getattr(obj.author, "mediaprofile", None)
        return media_profile.id if media_profile else None

    def get_video(self, obj):
        if not obj.video:
            return None
        return obj.video

    def get_embed_url(self, obj):
        if obj.source_type == "YOUTUBE" and obj.youtube_video_id:
            from .youtube import youtube_embed_url
            return youtube_embed_url(obj.youtube_video_id)
        return None

    def get_thumbnail(self, obj):
        if not obj.thumbnail:
            return None
        return obj.thumbnail

    def get_author_avatar(self, obj):
        if obj.source_type == "YOUTUBE" and obj.youtube_channel_id:
            from .youtube import youtube_channel_avatars_for
            return youtube_channel_avatars_for([obj.youtube_channel_id]).get(obj.youtube_channel_id)
        profile = getattr(obj.author, "profile", None)
        if profile and profile.avatar:
            return _media_url(self.context.get("request"), profile.avatar)
        return None

class StorySerializer(serializers.ModelSerializer):
    author = serializers.CharField(source="author.username", read_only=True)
    author_id = serializers.SerializerMethodField()
    author_avatar = serializers.SerializerMethodField()
    media = serializers.SerializerMethodField()
    thumbnail = serializers.SerializerMethodField()
    is_seen = serializers.SerializerMethodField()
    view_count = serializers.SerializerMethodField()

    class Meta:
        model = Story
        fields = [
            "id", "author", "author_id", "author_avatar", "media", "media_type",
            "thumbnail", "caption", "duration_seconds", "created_at", "expires_at",
            "is_seen", "view_count", "overlays",
        ]

    def get_author_id(self, obj):
        profile = getattr(obj.author, "mediaprofile", None)
        return profile.pk if profile else obj.author.id

    def get_author_avatar(self, obj):
        profile = getattr(obj.author, "profile", None)
        if profile and profile.avatar:
            return _media_url(self.context.get("request"), profile.avatar)
        return None

    def _abs(self, value):
        if not value:
            return None
        if str(value).startswith(("http://", "https://")):
            return value
        request = self.context.get("request")
        return request.build_absolute_uri(value) if request else value

    def get_media(self, obj):
        return self._abs(obj.media)

    def get_thumbnail(self, obj):
        return self._abs(obj.thumbnail or obj.media)

    def get_is_seen(self, obj):
        seen_ids = self.context.get("seen_story_ids")
        if isinstance(seen_ids, (set, list, dict)):
            return obj.id in seen_ids
        request = self.context.get("request")
        user = getattr(request, "user", None)
        if user and user.is_authenticated:
            return obj.views.filter(viewer=user).exists()
        return False

    def get_view_count(self, obj):
        annotated = getattr(obj, "view_count_annotated", None)
        if annotated is not None:
            return annotated
        return obj.views.count()


class StoryGroupSerializer(serializers.Serializer):
    author = serializers.CharField()
    author_id = serializers.IntegerField()
    author_avatar = serializers.CharField(allow_null=True)
    has_unseen = serializers.BooleanField()
    latest_at = serializers.DateTimeField()
    stories = StorySerializer(many=True)


class NotificationSerializer(serializers.ModelSerializer):
    actor_name = serializers.CharField(source="actor.username", read_only=True)
    actor_avatar = serializers.SerializerMethodField()
    time_ago = serializers.SerializerMethodField()

    class Meta:
        model = Notification
        fields = ["id", "recipient", "actor", "actor_name", "actor_avatar", "verb",
                  "target_type", "target_id", "extra_data", "is_read", "timestamp", "time_ago"]

    def get_actor_avatar(self, obj):
        request = self.context.get("request")
        profile = getattr(obj.actor, "profile", None)
        if profile and profile.avatar:
            return _media_url(request, profile.avatar)
        return None

    def get_time_ago(self, obj):
        from django.utils import timezone
        now = timezone.now()
        diff = now - obj.timestamp
        if diff.days > 0:
            return f"{diff.days}d ago"
        if diff.seconds >= 3600:
            return f"{diff.seconds // 3600}h ago"
        if diff.seconds >= 60:
            return f"{diff.seconds // 60}m ago"
        return "Just now"
