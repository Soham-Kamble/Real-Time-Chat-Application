from uuid import uuid4

from channels.testing import WebsocketCommunicator
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from mysite.asgi import application

from .consumers import MAX_FRAME_BYTES, MAX_FRAMES_PER_WINDOW
from .messages import MESSAGE_LIMIT, PAGE_SIZE
from .models import ChatMessage, ChatRoom, Mention, RoomMembership

User = get_user_model()


class RoomViewTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="owner")
        self.other = User.objects.create_user(username="visitor")
        self.room = ChatRoom.objects.create(name="Project chat", slug="project-chat", created_by=self.owner)
        self.client.force_login(self.owner)

    def test_home_redirects_to_rooms_and_missing_room_is_404(self):
        self.assertRedirects(self.client.get(reverse("home")), reverse("index"))
        self.assertEqual(self.client.get(reverse("chatroom", args=["missing"])).status_code, 404)

    def test_slug_generation_handles_collisions_long_names_and_non_ascii(self):
        slugs = []
        for name in ("a" * 100, "a" * 100, "東京"):
            response = self.client.post(reverse("create_room"), {"name": name})
            self.assertEqual(response.status_code, 302)
            room = ChatRoom.objects.latest("pk")
            self.assertEqual(room.created_by, self.owner)
            self.assertLessEqual(len(room.slug), 50)
            self.assertEqual(response.url, reverse("chatroom", args=[room.slug]))
            slugs.append(room.slug)
        self.assertEqual(len(set(slugs)), 3)
        self.assertTrue(slugs[2])

    def test_room_search_and_pagination(self):
        ChatRoom.objects.bulk_create([
            ChatRoom(name=f"Workspace {i}", slug=f"workspace-{i}", created_by=self.owner)
            for i in range(13)
        ])
        response = self.client.get(reverse("index"), {"q": "workspace", "page": 2})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "q=workspace&amp;page=1")
        self.assertEqual(len(response.context["page"].object_list), 1)
        self.assertNotContains(response, self.room.name)

    def test_room_deletion_requires_owner_post_and_csrf(self):
        url = reverse("delete_room", args=[self.room.slug])
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.owner)
        self.assertEqual(csrf_client.get(url).status_code, 405)
        self.assertEqual(csrf_client.post(url).status_code, 403)
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(url).status_code, 403)
        self.assertTrue(ChatRoom.objects.filter(pk=self.room.pk).exists())
        self.client.force_login(self.owner)
        self.assertRedirects(self.client.post(url), reverse("index"))
        self.assertFalse(ChatRoom.objects.filter(pk=self.room.pk).exists())

    def test_history_returns_recent_messages_then_pages_in_both_directions(self):
        rows = ChatMessage.objects.bulk_create([
            ChatMessage(room=self.room, user=self.owner, message_content=f"Message {i}")
            for i in range(PAGE_SIZE + 4)
        ])
        other_room = ChatRoom.objects.create(name="Other", slug="other", created_by=self.other)
        ChatMessage.objects.create(room=other_room, user=self.other, message_content="Other room")
        view = self.client.get(reverse("chatroom", args=[self.room.slug]))
        self.assertEqual(view.context["chat_messages"], rows[4:])
        self.assertTrue(view.context["has_older"])
        url = reverse("message_history", args=[self.room.pk])

        earlier = self.client.get(url, {"before": rows[4].pk})
        self.assertEqual([item["id"] for item in earlier.json()["messages"]], [str(row.pk) for row in rows[:4]])
        self.assertFalse(earlier.json()["has_more"])
        self.assertIn("no-store", earlier.headers["Cache-Control"])

        catchup = self.client.get(url, {"after": 0}).json()
        self.assertEqual([item["id"] for item in catchup["messages"]], [str(row.pk) for row in rows[:PAGE_SIZE]])
        self.assertTrue(catchup["has_more"])
        tail = self.client.get(url, {"after": catchup["messages"][-1]["id"]}).json()
        self.assertEqual([item["id"] for item in tail["messages"]], [str(row.pk) for row in rows[PAGE_SIZE:]])
        self.assertFalse(tail["has_more"])

    def test_history_validates_session_and_cursor(self):
        url = reverse("message_history", args=[self.room.pk])
        for query in ({"before": "-1"}, {"after": "9" * 20}, {"after": "0", "before": "1"}, {"after": ["1", "2"]}):
            with self.subTest(query=query):
                self.assertEqual(self.client.get(url, query).status_code, 400)
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 401)


@override_settings(ALLOWED_HOSTS=["testserver"])
class ChatSocketTests(TransactionTestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice")
        self.bob = User.objects.create_user(username="bob")
        self.room = ChatRoom.objects.create(name="Discussion", slug="discussion", created_by=self.alice)
        self.other_room = ChatRoom.objects.create(name="Other room", slug="other-room", created_by=self.bob)
        self.client.force_login(self.alice)
        self.async_client.cookies.update(self.client.cookies)
        self.bob_client = Client()
        self.bob_client.force_login(self.bob)

    def socket(self, client=None, slug=None, origin="http://testserver"):
        headers = [(b"origin", origin.encode("ascii"))]
        if client:
            headers.append((b"cookie", client.cookies[settings.SESSION_COOKIE_NAME].output(header="").strip().encode("ascii")))
        return WebsocketCommunicator(application, f"/ws/{slug or self.room.slug}/", headers=headers)

    async def test_connection_requires_session_allowed_origin_and_existing_room(self):
        for communicator in (
            self.socket(),
            self.socket(self.client, origin="https://other.example"),
            self.socket(self.client, slug="missing"),
        ):
            connected, _ = await communicator.connect()
            self.assertFalse(connected)
            await communicator.disconnect()

    async def test_messages_are_saved_broadcast_and_isolated_by_room(self):
        sender = self.socket(self.client)
        receiver = self.socket(self.bob_client)
        other = self.socket(self.bob_client, self.other_room.slug)
        sockets = (sender, receiver, other)
        for communicator in sockets:
            self.assertTrue((await communicator.connect())[0])
        try:
            client_id = str(uuid4())
            await sender.send_json_to({
                "message": "  Hello, Bob!  ",
                "client_id": client_id,
                "username": self.bob.username,
                "room": self.other_room.slug,
            })
            ack = await sender.receive_json_from()
            event = await receiver.receive_json_from()
            self.assertEqual(ack["type"], "ack")
            self.assertEqual(event["type"], "message")
            self.assertEqual(ack["client_id"], client_id)
            self.assertEqual(event["id"], ack["id"])
            self.assertEqual(event["username"], self.alice.username)
            self.assertEqual(event["message"], "Hello, Bob!")
            self.assertTrue(await other.receive_nothing())
            row = await ChatMessage.objects.aget(pk=ack["id"])
            self.assertEqual((row.user_id, row.room_id), (self.alice.pk, self.room.pk))
        finally:
            for communicator in sockets:
                await communicator.disconnect()

    async def test_reconnecting_with_same_message_reference_is_idempotent(self):
        client_id = str(uuid4())
        acknowledgements = []
        for _ in range(2):
            communicator = self.socket(self.client)
            self.assertTrue((await communicator.connect())[0])
            try:
                await communicator.send_json_to({"message": "One message", "client_id": client_id})
                acknowledgements.append(await communicator.receive_json_from())
            finally:
                await communicator.disconnect()
        self.assertEqual(acknowledgements[0], acknowledgements[1])
        self.assertEqual(await ChatMessage.objects.acount(), 1)

    async def test_invalid_frames_do_not_prevent_sending_valid_text(self):
        communicator = self.socket(self.client)
        self.assertTrue((await communicator.connect())[0])
        try:
            for bad_frame in ("oops", "[]", "{}", '{"message":3}', '{"message":"  "}'):
                await communicator.send_to(text_data=bad_frame)
                self.assertEqual((await communicator.receive_json_from())["type"], "error")
            for payload in ({"message": "x" * (MESSAGE_LIMIT + 1)}, {"message": "ok", "client_id": "invalid"}):
                await communicator.send_json_to(payload)
                self.assertEqual((await communicator.receive_json_from())["type"], "error")
            await communicator.send_to(bytes_data=b"binary")
            self.assertEqual((await communicator.receive_json_from())["type"], "error")
            await communicator.send_json_to({"message": "Valid text"})
            self.assertEqual((await communicator.receive_json_from())["type"], "ack")
            self.assertEqual(await ChatMessage.objects.acount(), 1)
        finally:
            await communicator.disconnect()

    async def test_logout_revokes_an_open_socket(self):
        communicator = self.socket(self.client)
        self.assertTrue((await communicator.connect())[0])
        try:
            response = await self.async_client.post(reverse("logout"))
            self.assertEqual(response.status_code, 302)
            await communicator.send_json_to({"message": "After logout"})
            event = await communicator.receive_output()
            self.assertEqual((event["type"], event["code"]), ("websocket.close", 4401))
            self.assertFalse(await ChatMessage.objects.aexists())
        finally:
            await communicator.disconnect()

    async def test_frame_size_and_rate_limits(self):
        communicator = self.socket(self.client)
        self.assertTrue((await communicator.connect())[0])
        try:
            await communicator.send_to(text_data="x" * (MAX_FRAME_BYTES + 1))
            self.assertEqual((await communicator.receive_output())["code"], 1009)
        finally:
            await communicator.disconnect()

        communicator = self.socket(self.client)
        self.assertTrue((await communicator.connect())[0])
        try:
            for _ in range(MAX_FRAMES_PER_WINDOW):
                await communicator.send_json_to({})
                self.assertEqual((await communicator.receive_json_from())["type"], "error")
            await communicator.send_json_to({})
            self.assertEqual((await communicator.receive_output())["code"], 4429)
            self.assertFalse(await ChatMessage.objects.aexists())
        finally:
            await communicator.disconnect()

    async def test_room_deletion_closes_existing_socket(self):
        communicator = self.socket(self.bob_client)
        self.assertTrue((await communicator.connect())[0])
        try:
            response = await self.async_client.post(reverse("delete_room", args=[self.room.slug]))
            self.assertEqual(response.status_code, 302)
            event = await communicator.receive_output()
            self.assertEqual((event["type"], event["code"]), ("websocket.close", 4404))
        finally:
            await communicator.disconnect()

    async def test_private_access_and_revocation_close_open_sockets(self):
        await ChatRoom.objects.filter(pk=self.room.pk).aupdate(is_private=True)
        membership = await RoomMembership.objects.acreate(room=self.room, user=self.bob)
        denied = self.socket(self.bob_client)
        self.assertFalse((await denied.connect())[0])
        await denied.disconnect()

        await RoomMembership.objects.filter(pk=membership.pk).aupdate(is_member=True)
        member = self.socket(self.bob_client)
        self.assertTrue((await member.connect())[0])
        try:
            url = reverse("remove_member", args=[self.room.slug, self.bob.pk])
            response = await self.async_client.post(url)
            self.assertEqual(response.status_code, 302)
            self.assertEqual((await member.receive_output())["code"], 4404)
        finally:
            await member.disconnect()

    async def test_mention_is_created_once_when_message_is_retried(self):
        communicator = self.socket(self.client)
        self.assertTrue((await communicator.connect())[0])
        try:
            payload = {"message": "Hey @bob, @bob.", "client_id": str(uuid4())}
            for _ in range(2):
                await communicator.send_json_to(payload)
                self.assertEqual((await communicator.receive_json_from())["type"], "ack")
            self.assertEqual(await Mention.objects.filter(recipient=self.bob).acount(), 1)
        finally:
            await communicator.disconnect()
