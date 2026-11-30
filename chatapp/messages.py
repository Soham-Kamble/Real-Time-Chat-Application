import re

from django.contrib.auth import get_user_model
from django.contrib.postgres.search import SearchQuery, SearchRank, SearchVector
from django.db import connection
from django.db.models import Q

from .models import ChatMessage, Mention, RoomMembership

MESSAGE_LIMIT = 2000
PAGE_SIZE = 30
MENTIONS = re.compile(r"(?<![\w.@+-])@([\w.@+-]+)")


def message_page(room_id, *, before=None, after=None):
    messages = ChatMessage.objects.filter(room_id=room_id).select_related("user")
    if after is not None:
        messages = messages.filter(pk__gt=after).order_by("pk")
    else:
        if before is not None:
            messages = messages.filter(pk__lt=before)
        messages = messages.order_by("-pk")

    page = list(messages[: PAGE_SIZE + 1])
    has_more = len(page) > PAGE_SIZE
    page = page[:PAGE_SIZE]
    if after is None:
        page.reverse()
    return page, has_more


def message_data(message):
    return {
        "id": str(message.pk),
        "sender_id": str(message.user_id),
        "username": message.user.get_username(),
        "message": message.message_content,
        "timestamp": message.date.isoformat(),
    }


def search_messages(room_id, text):
    messages = ChatMessage.objects.filter(room_id=room_id).select_related("user")
    if connection.vendor == "postgresql":
        vector = SearchVector("message_content", config="simple")
        query = SearchQuery(text, config="simple", search_type="websearch")
        return messages.alias(search_vector=vector).filter(search_vector=query).order_by(
            SearchRank(vector, query).desc(), "-pk"
        )
    return messages.filter(message_content__icontains=text).order_by("-pk")


def notify_mentions(message, room):
    names = set(MENTIONS.findall(message.message_content))
    if not names:
        return
    candidates = {name.rstrip(".") for name in names}
    users = get_user_model().objects.filter(
        username__in=names | candidates, is_active=True
    ).exclude(pk=message.user_id)
    if room.is_private:
        member_ids = RoomMembership.objects.filter(room=room, is_member=True).values("user_id")
        users = users.filter(Q(pk__in=member_ids) | Q(pk=room.created_by_id))
    users_by_name = dict(users.values_list("username", "pk"))
    recipients = {users_by_name.get(name) or users_by_name.get(name.rstrip(".")) for name in names}
    Mention.objects.bulk_create([
        Mention(message=message, recipient_id=user_id) for user_id in recipients if user_id is not None
    ])
