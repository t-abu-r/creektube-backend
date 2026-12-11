from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone
from cloudinary.models import CloudinaryField


class CategoryVideo(models.Model):
    name = models.CharField(max_length=100, unique=True)
    slug = models.SlugField(unique=True)

    def __str__(self):
        return self.name

    def count_videos(self):
        return self.videos.count() + self.snips.count()


class Tag(models.Model):
    """A community hashtag (`#music`, `#theneighbourhood`).

    Tags are extracted from titles and descriptions wherever they appear, and
    users can search/follow them via `/interests/<tag>`. Tag interest beats
    category interest in the ranking algorithm.
    """

    name = models.CharField(max_length=50, unique=True)

    def save(self, *args, **kwargs):
        self.name = (self.name or "").strip().lstrip("#").lower()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"#{self.name}"


class UserTitle(models.Model):
    """A grantable title with its own color, symbol and permission set.

    Superusers mint titles (e.g. "Moderator", "Official") and hand them out.
    Each title carries explicit permissions so a moderator can be restricted
    to content approval without account-deactivation rights.
    """

    name = models.CharField(max_length=50, unique=True)
    color = models.CharField(max_length=9, default="#e11d48")
    symbol = models.CharField(max_length=8, blank=True, default="")
    permissions = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def has_permission(self, permission):
        return permission in (self.permissions or [])


class MediaProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE)
    categories = models.JSONField(default=dict)
    tags = models.JSONField(default=dict)
    titles = models.ManyToManyField(UserTitle, blank=True, related_name="holders")
    moderator = models.BooleanField(default=False)
    official = models.BooleanField(default=False)
    banner = models.ImageField(upload_to='banners/', blank=True, null=True)

    def __str__(self):
        return self.user.username

    def granted_permissions(self):
        perms = set()
        for title in self.titles.all():
            perms.update(title.permissions or [])
        return perms

    def has_permission(self, permission):
        if self.user.is_superuser:
            return True
        return permission in self.granted_permissions()

    def is_moderator(self):
        if self.user.is_superuser:
            return True
        return self.moderator or any(
            p.startswith("mod.") for p in self.granted_permissions()
        )

    def is_official(self):
        if self.user.is_superuser:
            return True
        return self.official or any(
            p == "official.badge" for p in self.granted_permissions()
        )

    def title_payloads(self):
        return [
            {
                "id": title.pk,
                "name": title.name,
                "color": title.color,
                "symbol": title.symbol,
                "permissions": title.permissions or [],
            }
            for title in self.titles.all()
        ]


class ModActionLog(models.Model):
    ACTION_CHOICES = [
        ("deactivate", "Soft-ban (deactivate)"),
        ("reactivate", "Reactivate"),
    ]

    target = models.ForeignKey(User, on_delete=models.CASCADE, related_name="mod_action_logs")
    moderator = models.ForeignKey(User, on_delete=models.CASCADE, related_name="moderator_actions")
    action = models.CharField(max_length=20, choices=ACTION_CHOICES)
    reason = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.moderator.username} {self.action} {self.target.username}"


class Video(models.Model):
    VISIBILITY_CHOICES = [
        ("public", "Public"),
        ("unlisted", "Unlisted"),
        ("private", "Private"),
    ]
    SOURCE_TYPE_CHOICES = [
        ("KREEKTUBE", "Kreektube"),
        ("YOUTUBE", "YouTube"),
    ]
    CONTENT_TYPE_CHOICES = [
        ("VIDEO", "Video"),
        ("SNIP", "Snip"),
    ]

    author = models.ForeignKey(User, on_delete=models.CASCADE)
    category = models.ForeignKey(
        CategoryVideo,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="videos",
    )
    title = models.CharField(max_length=100)
    description = models.TextField()
    thumbnail = models.TextField(blank=True, default="")
    video = models.TextField(blank=True, default="")
    source_type = models.CharField(max_length=20, choices=SOURCE_TYPE_CHOICES, default="KREEKTUBE")
    content_type = models.CharField(max_length=10, choices=CONTENT_TYPE_CHOICES, default="VIDEO")
    duration = models.PositiveIntegerField(default=0, help_text="Length in seconds (0 when unknown)")
    youtube_video_id = models.CharField(max_length=11, blank=True, default="")
    youtube_channel_id = models.CharField(max_length=64, blank=True, default="")
    youtube_channel_name = models.CharField(max_length=255, blank=True, default="")
    video_public_id = models.CharField(max_length=255, blank=True, default="")
    thumbnail_public_id = models.CharField(max_length=255, blank=True, default="")
    visibility = models.CharField(max_length=10, choices=VISIBILITY_CHOICES, default="public")
    timestamp = models.DateTimeField(default=timezone.now)
    is_approved = models.BooleanField(default=False)
    view_count = models.PositiveIntegerField(default=0)
    tags = models.ManyToManyField(Tag, blank=True, related_name="videos")

    def __str__(self):
        return self.title


class Snip(models.Model):
    VISIBILITY_CHOICES = [
        ("public", "Public"),
        ("unlisted", "Unlisted"),
        ("private", "Private"),
    ]

    author = models.ForeignKey(User, on_delete=models.CASCADE)
    title = models.CharField(max_length=100)
    description = models.TextField(blank=True, default="")
    video = models.TextField()
    thumbnail = models.TextField(blank=True, default="")
    video_public_id = models.CharField(max_length=255, blank=True, default="")
    thumbnail_public_id = models.CharField(max_length=255, blank=True, default="")
    visibility = models.CharField(max_length=10, choices=VISIBILITY_CHOICES, default="public")
    timestamp = models.DateTimeField(auto_now_add=True)
    is_approved = models.BooleanField(default=False)
    view_count = models.PositiveIntegerField(default=0)
    like_count = models.PositiveIntegerField(default=0)
    duration = models.PositiveIntegerField(default=0, help_text="Length in seconds (0 when unknown)")
    category = models.ForeignKey(
        CategoryVideo,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="snips",
    )
    tags = models.ManyToManyField(Tag, blank=True, related_name="snips")
    dislike_count = models.PositiveIntegerField(default=0, help_text="Denormalized dislike counter for cheap sorting")

    class Meta:
        ordering = ['-timestamp']
        indexes = [
            models.Index(fields=['is_approved', 'visibility']),
            models.Index(fields=['-timestamp']),
            models.Index(fields=['-view_count']),
            models.Index(fields=['author', '-timestamp']),
        ]

    def __str__(self):
        return self.title


class SnipLike(models.Model):
    author = models.ForeignKey(User, on_delete=models.CASCADE)
    snip = models.ForeignKey(Snip, on_delete=models.CASCADE, related_name='likes')
    created_at = models.DateTimeField(auto_now_add=True, null=True)

    class Meta:
        unique_together = ['author', 'snip']

    def __str__(self):
        return f"{self.author.username} liked snip {self.snip.id}"


class SnipDislike(models.Model):
    """Negative feedback for a snip (dislike). Signals feed suppression."""
    author = models.ForeignKey(User, on_delete=models.CASCADE)
    snip = models.ForeignKey(Snip, on_delete=models.CASCADE, related_name='dislikes')
    created_at = models.DateTimeField(auto_now_add=True, null=True)

    class Meta:
        unique_together = ['author', 'snip']

    def __str__(self):
        return f"{self.author.username} disliked snip {self.snip.id}"


class SnipSave(models.Model):
    """A bookmarked snip. Saves are a strong positive interest signal."""
    author = models.ForeignKey(User, on_delete=models.CASCADE)
    snip = models.ForeignKey(Snip, on_delete=models.CASCADE, related_name='saves')
    created_at = models.DateTimeField(auto_now_add=True, null=True)

    class Meta:
        unique_together = ['author', 'snip']
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.author.username} saved snip {self.snip.id}"


class SnipFeedback(models.Model):
    """Misc snip feedback that feeds the recommendation engine.

    ``kind`` distinguishes feedback scoped to a specific snip vs. its creator
    or one of its topics so negative signals generalize instead of only hiding
    a single clip:

    * ``not_interested``           -- hide this snip
    * ``not_interested_creator``   -- damp the creator's content
    * ``not_interested_topic``     -- damp a topic (``tag``)
    * ``share``                    -- positive: shared this snip
    * ``report``                   -- report a snip
    """

    NOT_INTERESTED = "not_interested"
    NOT_INTERESTED_CREATOR = "not_interested_creator"
    NOT_INTERESTED_TOPIC = "not_interested_topic"
    SHARE = "share"
    REPORT = "report"
    KINDS = {
        NOT_INTERESTED,
        NOT_INTERESTED_CREATOR,
        NOT_INTERESTED_TOPIC,
        SHARE,
        REPORT,
    }
    KIND_CHOICES = [
        (NOT_INTERESTED, "Not interested (this snip)"),
        (NOT_INTERESTED_CREATOR, "Not interested in this creator"),
        (NOT_INTERESTED_TOPIC, "Not interested in this topic"),
        (SHARE, "Shared"),
        (REPORT, "Reported"),
    ]

    author = models.ForeignKey(User, on_delete=models.CASCADE)
    snip = models.ForeignKey(Snip, on_delete=models.CASCADE, related_name="feedbacks")
    kind = models.CharField(max_length=30, choices=KIND_CHOICES)
    creator = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.CASCADE, related_name="creator_feedbacks"
    )
    tag = models.ForeignKey(Tag, null=True, blank=True, on_delete=models.CASCADE, related_name="feedback_tags")
    reason = models.TextField(max_length=500, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["author", "kind"]),
            models.Index(fields=["author", "snip"]),
        ]

    def __str__(self):
        return f"{self.author.username} {self.kind} snip {self.snip_id}"


class Comment(models.Model):
    author = models.ForeignKey(User, on_delete=models.CASCADE)
    video = models.ForeignKey(Video, related_name="comments", on_delete=models.CASCADE, null=True, blank=True)
    snip = models.ForeignKey('Snip', related_name="comments", on_delete=models.CASCADE, null=True, blank=True)
    text = models.TextField(max_length=500)
    timestamp = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True, null=True)
    is_pinned = models.BooleanField(default=False)
    edited = models.BooleanField(default=False)
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.CASCADE, related_name='replies')


class CommentLike(models.Model):
    author = models.ForeignKey(User, on_delete=models.CASCADE)
    comment = models.ForeignKey(Comment, on_delete=models.CASCADE, related_name='likes')
    created_at = models.DateTimeField(auto_now_add=True, null=True)

    class Meta:
        unique_together = ['author', 'comment']

    def __str__(self):
        return f"{self.author.username} liked comment {self.comment.id}"


class Like(models.Model):
    author = models.ForeignKey(User, on_delete=models.CASCADE)
    video = models.ForeignKey(Video, on_delete=models.CASCADE, related_name='likes')
    created_at = models.DateTimeField(auto_now_add=True, null=True)

    def __str__(self):
        return f"{self.author.username} Piked {self.video.title}"


class DisPike(models.Model):
    author = models.ForeignKey(User, on_delete=models.CASCADE)
    video = models.ForeignKey(Video, on_delete=models.CASCADE, related_name='dispikes')
    created_at = models.DateTimeField(auto_now_add=True, null=True)

    def __str__(self):
        return f"{self.author.username} DisPiked {self.video.title}"


class Creek(models.Model):
    author = models.ForeignKey(User, on_delete=models.CASCADE)
    account = models.ForeignKey(MediaProfile, on_delete=models.CASCADE, related_name='account')
    created_at = models.DateTimeField(auto_now_add=True, null=True)

    def __str__(self):
        return f"{self.author.username} Creeked {self.account.user.username}"


class YouTubeChannelFollow(models.Model):
    """A Kreektube user "creeking" a YouTube channel.

    YouTube channels are followed by channel ID. They surface in the
    following feed (read-only) alongside Kreektube creators the user creeks.
    """

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="youtube_channel_follows")
    channel_id = models.CharField(max_length=64)
    channel_name = models.CharField(max_length=255, default="")
    channel_thumbnail = models.TextField(blank=True, default="")
    channel_handle = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ["user", "channel_id"]
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.user.username} creeks {self.channel_name or self.channel_id}"


class WatchEvent(models.Model):
    """Records individual watch sessions for retention tracking and spam prevention.
    Each user can have at most 6 views per video/snip, with time gaps enforced.
    Excess views are deleted automatically."""
    user = models.ForeignKey(User, on_delete=models.CASCADE, null=True, blank=True)
    video = models.ForeignKey(Video, on_delete=models.CASCADE, related_name='watch_events', null=True, blank=True)
    snip = models.ForeignKey('Snip', on_delete=models.CASCADE, related_name='watch_events', null=True, blank=True)
    timestamp = models.DateTimeField(auto_now_add=True)
    duration_watched = models.PositiveIntegerField(default=0, help_text="Seconds watched")
    session_id = models.CharField(max_length=64, blank=True, default="",
                                  help_text="Rough session grouping: events from same user within 30min share a session_id")

    class Meta:
        indexes = [
            models.Index(fields=['video', 'timestamp']),
            models.Index(fields=['snip', 'timestamp']),
            models.Index(fields=['user', 'video']),
            models.Index(fields=['user', 'snip']),
            models.Index(fields=['session_id']),
        ]

    def __str__(self):
        user_str = self.user.username if self.user else "anon"
        target = self.video.title if self.video else (self.snip.title if self.snip else "?")
        return f"{user_str} watched {target} ({self.duration_watched}s)"


class UploadRateLimit(models.Model):
    """Tracks upload frequency per user for spam prevention."""
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=['user', 'uploaded_at']),
        ]


class Notification(models.Model):
    NOTIFICATION_TYPES = [
        ("comment", "New comment on your video"),
        ("reply", "Reply to your comment"),
        ("like", "Someone liked your video"),
        ("subscribe", "New subscriber"),
        ("mention", "You were mentioned"),
    ]

    recipient = models.ForeignKey(User, on_delete=models.CASCADE, related_name="notifications")
    actor = models.ForeignKey(User, on_delete=models.CASCADE, related_name="actor_notifications")
    verb = models.CharField(max_length=20, choices=NOTIFICATION_TYPES)
    target_type = models.CharField(max_length=20, blank=True, default="")
    target_id = models.PositiveIntegerField(null=True, blank=True)
    extra_data = models.JSONField(default=dict, blank=True)
    is_read = models.BooleanField(default=False)
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-timestamp"]
        indexes = [
            models.Index(fields=["recipient", "-timestamp"]),
            models.Index(fields=["recipient", "is_read"]),
        ]

    def __str__(self):
        return f"{self.actor.username} {self.verb} -> {self.recipient.username}"

class Story(models.Model):
    MEDIA_IMAGE = "image"
    MEDIA_VIDEO = "video"
    MEDIA_CHOICES = [
        (MEDIA_IMAGE, "Image"),
        (MEDIA_VIDEO, "Video"),
    ]

    author = models.ForeignKey(User, on_delete=models.CASCADE, related_name="stories")
    media = models.TextField()
    media_type = models.CharField(max_length=10, choices=MEDIA_CHOICES, default=MEDIA_IMAGE)
    thumbnail = models.TextField(blank=True, default="")
    caption = models.CharField(max_length=300, blank=True, default="")
    duration_seconds = models.PositiveIntegerField(default=5)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(db_index=True)
    media_public_id = models.CharField(max_length=255, blank=True, default="")
    thumbnail_public_id = models.CharField(max_length=255, blank=True, default="")
    overlays = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["created_at"]
        indexes = [
            models.Index(fields=["author", "expires_at"]),
            models.Index(fields=["expires_at", "created_at"]),
        ]

    def __str__(self):
        return f"Story({self.author_id}, {self.media_type}, {self.created_at})"

    @property
    def is_active(self):
        return self.expires_at > timezone.now()


class StoryView(models.Model):
    story = models.ForeignKey(Story, on_delete=models.CASCADE, related_name="views")
    viewer = models.ForeignKey(User, on_delete=models.CASCADE, related_name="story_views")
    viewed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ["story", "viewer"]
        indexes = [
            models.Index(fields=["story", "viewed_at"]),
            models.Index(fields=["viewer", "viewed_at"]),
        ]

    def __str__(self):
        return f"{self.viewer_id} viewed story {self.story_id}"
