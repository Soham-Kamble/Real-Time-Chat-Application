from functools import partial
from uuid import uuid4

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.text import slugify
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from .forms import ChatRoomForm, InviteForm
from .messages import MESSAGE_LIMIT, message_data, message_page, search_messages
from .models import ChatMessage, ChatRoom, RoomMembership
from .rooms import notify_room, parse_message_id, room_members, with_unread_counts


@login_required
@require_safe
@never_cache
def index(request):
    query = request.GET.get("q", "").replace("\x00", "").strip()[:100]
    rooms = ChatRoom.objects.visible_to(request.user.pk).select_related("created_by").order_by("-id")
    if query:
        rooms = rooms.filter(name__icontains=query)
    page = Paginator(with_unread_counts(rooms, request.user.pk), 12).get_page(request.GET.get("page"))
    return render(request, "chatapp/index.html", {"page": page, "query": query})


@login_required
@require_safe
@never_cache
def chatroom(request, slug):
    user_id = request.user.pk
    room = get_object_or_404(ChatRoom.objects.visible_to(user_id).select_related("created_by"), slug=slug)
    focused = None
    if "message" in request.GET:
        focused = get_object_or_404(
            ChatMessage, room_id=room.pk, pk=parse_message_id(request.GET.get("message"))
        )
    if focused:
        messages, has_older = message_page(room.pk, before=focused.pk)
        messages.append(focused)
    else:
        messages, has_older = message_page(room.pk)
    cursor = RoomMembership.objects.filter(room_id=room.pk, user_id=user_id).values_list("last_read_id", flat=True).first() or 0
    owner = room.created_by_id == user_id
    return render(request, "chatapp/room.html", {
        "chatroom": room,
        "chat_messages": messages,
        "has_older": has_older,
        "message_limit": MESSAGE_LIMIT,
        "focused": focused,
        "read_cursor": cursor,
        "is_owner": owner,
        "members": room_members(room) if room.is_private and owner else (),
        "invite_form": InviteForm(),
    })


@require_safe
@never_cache
def message_history(request, room_id):
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Sign in to view messages."}, status=401)
    if not ChatRoom.objects.visible_to(request.user.pk).filter(pk=room_id).exists():
        return JsonResponse({"error": "This room is no longer available."}, status=404)

    cursors = {}
    for name in ("before", "after"):
        if name not in request.GET:
            continue
        value = parse_message_id(request.GET[name])
        if value is None or len(request.GET.getlist(name)) != 1:
            return JsonResponse({"error": "Invalid message cursor."}, status=400)
        cursors[name] = value
    if len(cursors) > 1:
        return JsonResponse({"error": "Supply one message cursor."}, status=400)
    messages, has_more = message_page(room_id, **cursors)
    return JsonResponse({"messages": [message_data(message) for message in messages], "has_more": has_more})


@require_POST
@never_cache
def mark_read(request, room_id):
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Sign in to mark messages read."}, status=401)
    message_id = parse_message_id(request.POST.get("message_id"))
    if not message_id:
        return JsonResponse({"error": "Invalid message reference."}, status=400)
    user_id = request.user.pk
    with transaction.atomic():
        room = ChatRoom.objects.select_for_update().filter(pk=room_id).first()
        if room is None or not ChatRoom.objects.visible_to(user_id).filter(pk=room_id).exists():
            return JsonResponse({"error": "This room is no longer available."}, status=404)
        if not ChatMessage.objects.filter(pk=message_id, room_id=room_id).exists():
            return JsonResponse({"error": "Invalid message reference."}, status=400)
        membership, _ = RoomMembership.objects.get_or_create(room=room, user_id=user_id)
        RoomMembership.objects.filter(pk=membership.pk, last_read_id__lt=message_id).update(last_read_id=message_id)
    return JsonResponse({"last_read_id": str(max(membership.last_read_id, message_id))})


@login_required
@require_safe
@never_cache
def room_search(request, slug):
    room = get_object_or_404(ChatRoom.objects.visible_to(request.user.pk), slug=slug)
    query = request.GET.get("q", "").replace("\x00", "").strip()[:120]
    results = search_messages(room.pk, query) if query else ()
    page = Paginator(results, 20).get_page(request.GET.get("page"))
    return render(request, "chatapp/search.html", {"chatroom": room, "query": query, "page": page})


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def create_room(request):
    form = ChatRoomForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        room = form.save(commit=False)
        room.created_by = request.user
        max_length = ChatRoom._meta.get_field("slug").max_length
        base = (slugify(room.name) or "room")[:max_length].rstrip("-_") or "room"
        room.slug = base
        try:
            with transaction.atomic():
                room.save()
        except IntegrityError:
            if not ChatRoom.objects.filter(slug=base).exists():
                raise
            suffix = uuid4().hex[:12]
            room.slug = f"{base[:max_length - len(suffix) - 1].rstrip('-_')}-{suffix}"
            room.save()
        return redirect("chatroom", slug=room.slug)
    return render(request, "chatapp/create_room.html", {"form": form})


@login_required
@require_POST
def delete_room(request, slug):
    with transaction.atomic():
        room = get_object_or_404(ChatRoom.objects.visible_to(request.user.pk).select_for_update(), slug=slug)
        if room.created_by_id != request.user.pk:
            raise PermissionDenied
        room_id = room.pk
        room.delete()
        transaction.on_commit(partial(notify_room, room_id, {"type": "chat.room_deleted"}))
    return redirect("index")
