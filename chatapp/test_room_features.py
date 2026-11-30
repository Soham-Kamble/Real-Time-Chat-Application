from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from .messages import notify_mentions
from .models import ChatMessage, ChatRoom, Mention, RoomInvite, RoomMembership


class PrivateRoomTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.owner = users.create_user(username="alice")
        self.recipient = users.create_user(username="bob")
        self.outsider = users.create_user(username="carol")
        self.client.force_login(self.owner)
        self.member_client = Client()
        self.member_client.force_login(self.recipient)
        self.outsider_client = Client()
        self.outsider_client.force_login(self.outsider)
        response = self.client.post(reverse("create_room"), {"name": "Design team", "is_private": "on"})
        self.room = ChatRoom.objects.get(slug="design-team")
        self.room_url = reverse("chatroom", args=[self.room.slug])
        self.assertRedirects(response, self.room_url)
        self.message = ChatMessage.objects.create(room=self.room, user=self.owner, message_content="Design backlog")

    def test_user_bound_invitation_and_permission_removal(self):
        invite_url = reverse("invite_member", args=[self.room.slug])
        self.assertNotContains(self.member_client.get(reverse("index")), self.room.name)
        self.assertEqual(self.member_client.get(self.room_url).status_code, 404)
        self.assertEqual(self.member_client.get(reverse("message_history", args=[self.room.pk])).status_code, 404)
        self.assertEqual(self.member_client.get(reverse("room_search", args=[self.room.slug])).status_code, 404)
        self.assertEqual(self.member_client.post(reverse("mark_read", args=[self.room.pk]), {"message_id": self.message.pk}).status_code, 404)
        self.assertRedirects(self.client.post(invite_url, {"username": self.recipient.username}), self.room_url)
        invitation = RoomInvite.objects.get(recipient=self.recipient)
        accept = reverse("respond_to_invite", args=[invitation.pk, "accept"])
        self.assertContains(self.member_client.get(reverse("inbox")), self.room.name)
        self.assertNotContains(self.outsider_client.get(reverse("inbox")), self.room.name)
        self.assertEqual(self.outsider_client.post(accept).status_code, 404)
        self.assertEqual(self.member_client.get(accept).status_code, 405)
        self.assertRedirects(self.member_client.post(accept), self.room_url)
        self.assertContains(self.member_client.get(self.room_url), self.message.message_content)
        members_url = reverse("members_fragment", args=[self.room.slug])
        self.assertContains(self.client.get(members_url), "Remove bob")
        self.assertEqual(self.member_client.get(members_url).status_code, 404)
        self.assertEqual(self.member_client.post(invite_url, {"username": "carol"}).status_code, 403)

        url = reverse("remove_member", args=[self.room.slug, self.recipient.pk])
        self.assertEqual(self.member_client.post(url).status_code, 403)
        self.assertRedirects(self.client.post(url), self.room_url)
        self.assertEqual(self.member_client.get(self.room_url).status_code, 404)

    def test_expired_invitation_is_hidden_and_cannot_be_accepted(self):
        invite = RoomInvite.objects.create(room=self.room, recipient=self.recipient)
        RoomInvite.objects.filter(pk=invite.pk).update(sent_at=timezone.now() - timedelta(days=8))
        self.assertNotContains(self.member_client.get(reverse("inbox")), self.room.name)
        self.assertEqual(self.member_client.post(reverse("respond_to_invite", args=[invite.pk, "accept"])).status_code, 404)

    def test_read_cursor_is_shared_across_devices_and_never_moves_backward(self):
        RoomMembership.objects.create(room=self.room, user=self.recipient, is_member=True)
        other_device = Client()
        other_device.force_login(self.recipient)
        recent = ChatMessage.objects.create(room=self.room, user=self.owner, message_content="New decision")
        other = ChatRoom.objects.create(name="Open room", slug="different", created_by=self.owner)
        wrong_room = ChatMessage.objects.create(room=other, user=self.owner, message_content="Different room")
        action = reverse("mark_read", args=[self.room.pk])
        activity = reverse("activity")
        self.assertEqual(other_device.get(activity, {"room": self.room.pk}).json()["room_counts"][str(self.room.pk)], 2)
        self.assertEqual(self.member_client.post(action, {"message_id": wrong_room.pk}).status_code, 400)
        self.assertEqual(self.member_client.post(action, {"message_id": recent.pk}).json()["last_read_id"], str(recent.pk))
        self.assertEqual(other_device.post(action, {"message_id": self.message.pk}).json()["last_read_id"], str(recent.pk))
        self.assertEqual(other_device.get(activity, {"room": self.room.pk}).json()["room_counts"][str(self.room.pk)], 0)

    def test_search_focus_and_mentions_respect_room_membership(self):
        RoomMembership.objects.create(room=self.room, user=self.recipient, is_member=True)
        message = ChatMessage.objects.create(room=self.room, user=self.owner, message_content="Milestone @bob, @bob. @carol")
        notify_mentions(message, self.room)
        mention = Mention.objects.get(message=message)
        self.assertEqual(mention.recipient_id, self.recipient.pk)
        self.assertContains(self.member_client.get(reverse("inbox")), "Milestone")
        self.assertNotContains(self.outsider_client.get(reverse("inbox")), "Milestone")
        search = reverse("room_search", args=[self.room.slug])
        results = self.member_client.get(search, {"q": "milestone"})
        self.assertContains(results, f"?message={message.pk}#message-{message.pk}")
        focus = self.member_client.get(self.room_url, {"message": message.pk})
        self.assertContains(focus, 'data-focused="true"')
        self.assertContains(focus, "Milestone")
        action = reverse("open_mention", args=[mention.pk])
        self.assertEqual(self.outsider_client.post(action).status_code, 404)
        self.assertEqual(self.member_client.post(action).url, f"{self.room_url}?message={message.pk}#message-{message.pk}")
        mention.refresh_from_db()
        self.assertTrue(mention.is_read)
