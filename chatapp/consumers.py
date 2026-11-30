import json
import logging
from collections import deque
from time import monotonic
from uuid import UUID

from channels.auth import get_user
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.db import transaction

from .messages import MESSAGE_LIMIT, message_data, notify_mentions
from .models import ChatMessage, ChatRoom
from .rooms import room_group

logger = logging.getLogger(__name__)
MAX_FRAME_BYTES = 16_384
MAX_FRAMES_PER_WINDOW = 12
RATE_WINDOW_SECONDS = 5


class ChatConsumer(AsyncJsonWebsocketConsumer):
    group_name = None

    async def connect(self):
        user = self.scope["user"]
        if not user.is_authenticated or not user.is_active:
            await self.close(code=4401)
            return

        slug = self.scope["url_route"]["kwargs"]["slug"]
        room_id = await ChatRoom.objects.visible_to(user.pk).filter(slug=slug).values_list("pk", flat=True).afirst()
        if room_id is None:
            await self.close(code=4404)
            return

        self.room_id = room_id
        self.frames = deque()
        group_name = room_group(room_id)
        await self.channel_layer.group_add(group_name, self.channel_name)
        self.group_name = group_name
        if not await self.can_access(user.pk):
            return
        await self.accept()

    async def disconnect(self, close_code):
        if self.group_name is not None:
            await self.channel_layer.group_discard(self.group_name, self.channel_name)

    async def receive(self, text_data=None, bytes_data=None, **kwargs):
        now = monotonic()
        while self.frames and now - self.frames[0] >= RATE_WINDOW_SECONDS:
            self.frames.popleft()
        if len(self.frames) >= MAX_FRAMES_PER_WINDOW:
            await self.close(code=4429)
            return
        self.frames.append(now)

        if text_data is None:
            await self.send_error("Send a JSON text message.")
            return
        if len(text_data.encode("utf-8")) > MAX_FRAME_BYTES:
            await self.close(code=1009)
            return
        try:
            data = json.loads(text_data)
        except (ValueError, RecursionError):
            await self.send_error("Send a JSON object.")
            return
        if not isinstance(data, dict):
            await self.send_error("Send a JSON object.")
            return
        await self.receive_json(data)

    async def receive_json(self, content, **kwargs):
        message = content.get("message")
        message = message.strip() if isinstance(message, str) else ""
        try:
            message.encode("utf-8")
        except UnicodeEncodeError:
            await self.send_error("Message contains invalid text.")
            return
        if not message or len(message) > MESSAGE_LIMIT or "\x00" in message:
            await self.send_error(f"Enter a message between 1 and {MESSAGE_LIMIT} characters.")
            return

        client_id = content.get("client_id")
        if client_id is not None:
            try:
                client_id = UUID(client_id)
            except (ValueError, AttributeError, TypeError):
                await self.send_error("Invalid message reference.")
                return

        user = await self.current_user()
        if user is None:
            return
        saved, created = await self.save_message(user, message, client_id)
        if saved is None:
            await self.close(code=4404)
            return
        if saved["message"] != message:
            await self.send_error("This message reference has already been used.")
            return

        if created:
            try:
                await self.channel_layer.group_send(self.group_name, {
                    "type": "chat.message",
                    "message": saved,
                    "origin": self.channel_name,
                })
            except Exception:
                logger.exception("Broadcast failed for saved message %s", saved["id"])
        await self.send_json({"type": "ack", **saved, "client_id": str(client_id) if client_id else None})

    async def current_user(self):
        # AuthMiddleware caches the opening session. Reload it to honor logout and expiry.
        session = self.scope["session"]
        fresh_session = session.__class__(session_key=session.session_key)
        user = await get_user({"session": fresh_session})
        if user.is_authenticated and user.is_active and user.pk == self.scope["user"].pk:
            return user
        await self.close(code=4401)
        return None

    async def send_error(self, detail):
        await self.send_json({"type": "error", "detail": detail})

    async def can_access(self, user_id):
        if await ChatRoom.objects.visible_to(user_id).filter(pk=self.room_id).aexists():
            return True
        await self.close(code=4404)
        return False

    async def chat_message(self, event):
        if event["origin"] == self.channel_name:
            return
        user = await self.current_user()
        if user is not None and await self.can_access(user.pk):
            await self.send_json({"type": "message", **event["message"]})

    async def chat_access_revoked(self, event):
        if self.scope["user"].pk == event["user_id"]:
            await self.can_access(event["user_id"])

    async def chat_room_deleted(self, event):
        await self.close(code=4404)

    @database_sync_to_async
    def save_message(self, user, message, client_id):
        # Serialize inserts per room so increasing IDs can be used for history catch-up.
        with transaction.atomic():
            room = ChatRoom.objects.select_for_update().filter(pk=self.room_id).first()
            if room is None or (room.is_private and not ChatRoom.objects.visible_to(user.pk).filter(pk=room.pk).exists()):
                return None, False
            if client_id is None:
                saved = ChatMessage.objects.create(room=room, user=user, message_content=message)
                created = True
            else:
                saved, created = ChatMessage.objects.get_or_create(
                    room=room, user=user, client_id=client_id, defaults={"message_content": message}
                )
            if created:
                notify_mentions(saved, room)
            return message_data(saved), created
