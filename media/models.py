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
    the single item.
    """

    KIND_NOT_INTERESTED = "not_interested"
    KIND_HIDE_AUTHOR = "hide_author"
    KIND_HIDE_TOPIC = "hide_topic"
    KIND_CHOICES = [
        (KIND_NOT_INTERESTED, "Not interested"),
        (KIND_HIDE_AUTHOR, "Don't recommend creator"),
        (KIND_HIDE_TOPIC, "Don't recommend this topic"),
    ]

    author = models.ForeignKey(User, on_delete=models.CASCADE, related_name="snip_feedback")
    snip = models.ForeignKey(Snip, on_delete=models.CASCADE, related_name="feedback")
    kind = models.CharField(max_length=30, choices=KIND_CHOICES)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ["author", "snip", "kind"]
        indexes = [
            models.Index(fields=["author", "kind"]),
            models.Index(fields=["snip", "kind"]),
        ]

    def __str__(self):
        return f"{self.author_id} {self.kind} snip={self.snip_id}"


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
