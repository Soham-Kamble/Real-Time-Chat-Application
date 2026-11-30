import logging

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db.models import BigIntegerField, Count, OuterRef, Subquery, Value
from django.db.models.functions import Coalesce

from .models import ChatMessage, RoomMembership

logger = logging.getLogger(__name__)


def room_group(room_id):
    return f"chat.room.{room_id}"


def notify_room(room_id, event):
    try:
        async_to_sync(get_channel_layer().group_send)(room_group(room_id), event)
    except Exception:
        logger.exception("Unable to broadcast %s for room %s", event["type"], room_id)


def room_members(room):
    return (
        RoomMembership.objects.filter(room=room, is_member=True).exclude(user_id=room.created_by_id)
        .select_related("user").order_by("user__username")
    )


def with_unread_counts(rooms, user_id):
    cursor = RoomMembership.objects.filter(room_id=OuterRef("pk"), user_id=user_id).values("last_read_id")
    rooms = rooms.annotate(read_cursor=Coalesce(Subquery(cursor), Value(0), output_field=BigIntegerField()))
    unread = (
        ChatMessage.objects.filter(room_id=OuterRef("pk"), pk__gt=OuterRef("read_cursor"))
        .exclude(user_id=user_id)
        .order_by()
        .values("room_id")
        .annotate(total=Count("pk"))
        .values("total")
    )
    return rooms.annotate(unread_count=Coalesce(Subquery(unread), Value(0)))


def parse_message_id(value):
    if value and len(value) <= 19 and value.isascii() and value.isdecimal():
        number = int(value)
        if number <= 2**63 - 1:
            return number
    return None
