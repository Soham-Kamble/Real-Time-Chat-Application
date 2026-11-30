from django.conf import settings
from django.db import models


class ChatRoomQuerySet(models.QuerySet):
    def visible_to(self, user_id):
        membership = RoomMembership.objects.filter(
            room_id=models.OuterRef("pk"), user_id=user_id, is_member=True
        )
        return self.filter(
            models.Q(is_private=False) | models.Q(created_by_id=user_id) | models.Exists(membership)
        )


class ChatRoom(models.Model):
    name = models.CharField(max_length=100)
    slug = models.SlugField(unique=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True)
    is_private = models.BooleanField(default=False)

    objects = ChatRoomQuerySet.as_manager()

    def __str__(self):
        return self.name


class ChatMessage(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    room = models.ForeignKey(ChatRoom, on_delete=models.CASCADE)
    message_content = models.TextField()
    date = models.DateTimeField(auto_now_add=True)
    client_id = models.UUIDField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ("id",)
        indexes = [models.Index(fields=["room", "id"], name="chat_message_room_id_idx")]
        constraints = [
            models.UniqueConstraint(
                fields=["room", "user", "client_id"], name="chat_message_unique_client_id"
            )
        ]


class RoomMembership(models.Model):
    room = models.ForeignKey(ChatRoom, on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    is_member = models.BooleanField(default=False)
    last_read_id = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["room", "user"], name="chat_unique_room_member")
        ]


class RoomInvite(models.Model):
    room = models.ForeignKey(ChatRoom, on_delete=models.CASCADE)
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    sent_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["room", "recipient"], name="chat_unique_room_invite")
        ]


class Mention(models.Model):
    message = models.ForeignKey(ChatMessage, on_delete=models.CASCADE)
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    is_read = models.BooleanField(default=False)

    class Meta:
        indexes = [models.Index(fields=["recipient", "is_read", "-id"], name="chat_mention_inbox_idx")]
        constraints = [
            models.UniqueConstraint(fields=["message", "recipient"], name="chat_unique_message_mention")
        ]
