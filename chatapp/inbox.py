from datetime import timedelta
from functools import partial

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from .forms import InviteForm
from .models import ChatRoom, Mention, RoomInvite, RoomMembership
from .rooms import notify_room, parse_message_id, room_members, with_unread_counts

INVITE_LIFETIME = timedelta(days=7)


def pending_invites(user_id):
    return RoomInvite.objects.filter(
        recipient_id=user_id, room__is_private=True, sent_at__gte=timezone.now() - INVITE_LIFETIME
    )


def visible_mentions(user_id):
    rooms = ChatRoom.objects.visible_to(user_id).values("pk")
    return Mention.objects.filter(recipient_id=user_id, message__room_id__in=rooms)


@login_required
@require_safe
@never_cache
def inbox(request):
    user_id = request.user.pk
    invitations = pending_invites(user_id).select_related("room__created_by").order_by("-sent_at")
    mentions = visible_mentions(user_id).select_related("message__room", "message__user").order_by("-id")
    return render(request, "chatapp/inbox.html", {
        "invitations": Paginator(invitations, 15).get_page(request.GET.get("invite_page")),
        "mentions": Paginator(mentions, 15).get_page(request.GET.get("page")),
    })


@require_safe
@never_cache
def activity(request):
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Sign in to view activity."}, status=401)
    user_id = request.user.pk
    ids = [parse_message_id(value) for value in request.GET.getlist("room")[:12]]
    rooms = ChatRoom.objects.visible_to(user_id).filter(pk__in=[pk for pk in ids if pk])
    return JsonResponse({
        "inbox_count": pending_invites(user_id).count() + visible_mentions(user_id).filter(is_read=False).count(),
        "room_counts": {str(pk): count for pk, count in with_unread_counts(rooms, user_id).values_list("pk", "unread_count")},
    })


@login_required
@require_safe
@never_cache
def members_fragment(request, slug):
    room = get_object_or_404(ChatRoom, slug=slug, created_by_id=request.user.pk, is_private=True)
    return render(request, "chatapp/member_list.html", {"chatroom": room, "members": room_members(room)})


@login_required
@require_POST
def invite_member(request, slug):
    user_id = request.user.pk
    with transaction.atomic():
        room = get_object_or_404(ChatRoom.objects.visible_to(user_id).select_for_update(), slug=slug)
        if room.created_by_id != user_id or not room.is_private:
            raise PermissionDenied
        form = InviteForm(request.POST)
        recipient = None
        if form.is_valid():
            recipient = get_user_model().objects.filter(
                username=form.cleaned_data["username"], is_active=True
            ).exclude(pk=user_id).first()
        if recipient is None:
            messages.error(request, "Enter another user's exact WaveChat username.")
        elif RoomMembership.objects.filter(room=room, user=recipient, is_member=True).exists():
            messages.info(request, "That user already belongs to this room.")
        else:
            RoomInvite.objects.update_or_create(room=room, recipient=recipient)
            messages.success(request, "Invitation sent. It will appear in their inbox.")
    return redirect("chatroom", slug=slug)


@login_required
@require_POST
def respond_to_invite(request, invite_id, decision):
    if decision not in ("accept", "decline"):
        raise PermissionDenied
    user_id = request.user.pk
    with transaction.atomic():
        room_id = get_object_or_404(pending_invites(user_id), pk=invite_id).room_id
        room = get_object_or_404(ChatRoom.objects.select_for_update(), pk=room_id, is_private=True)
        invite = get_object_or_404(pending_invites(user_id), pk=invite_id, room_id=room_id)
        if decision == "accept":
            RoomMembership.objects.update_or_create(room=room, user_id=user_id, defaults={"is_member": True})
        invite.delete()
    if decision == "accept":
        return redirect("chatroom", slug=room.slug)
    return redirect("inbox")


@login_required
@require_POST
def remove_member(request, slug, user_id):
    owner_id = request.user.pk
    with transaction.atomic():
        room = get_object_or_404(ChatRoom.objects.visible_to(owner_id).select_for_update(), slug=slug)
        if room.created_by_id != owner_id or not room.is_private or user_id == owner_id:
            raise PermissionDenied
        RoomMembership.objects.filter(room=room, user_id=user_id).delete()
        RoomInvite.objects.filter(room=room, recipient_id=user_id).delete()
        Mention.objects.filter(message__room=room, recipient_id=user_id).delete()
        transaction.on_commit(partial(notify_room, room.pk, {"type": "chat.access_revoked", "user_id": user_id}))
    messages.success(request, "Room access removed.")
    return redirect("chatroom", slug=slug)


@login_required
@require_POST
def open_mention(request, mention_id):
    mention = get_object_or_404(
        visible_mentions(request.user.pk).select_related("message__room"), pk=mention_id
    )
    if not mention.is_read:
        Mention.objects.filter(pk=mention.pk).update(is_read=True)
    return redirect(reverse(
        "chatroom", args=[mention.message.room.slug],
        query={"message": mention.message_id}, fragment=f"message-{mention.message_id}",
    ))
