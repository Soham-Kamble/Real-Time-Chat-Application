from django.urls import path

from . import inbox, views

urlpatterns = [
    path("", views.index, name="index"),
    path("rooms/create/", views.create_room, name="create_room"),
    path("delete/<slug:slug>/", views.delete_room, name="delete_room"),
    path("history/<int:room_id>/", views.message_history, name="message_history"),
    path("read/<int:room_id>/", views.mark_read, name="mark_read"),
    path("activity/counts/", inbox.activity, name="activity"),
    path("activity/inbox/", inbox.inbox, name="inbox"),
    path("activity/invitations/<int:invite_id>/<str:decision>/", inbox.respond_to_invite, name="respond_to_invite"),
    path("activity/mentions/<int:mention_id>/", inbox.open_mention, name="open_mention"),
    path("<slug:slug>/search/", views.room_search, name="room_search"),
    path("<slug:slug>/invite/", inbox.invite_member, name="invite_member"),
    path("<slug:slug>/members/", inbox.members_fragment, name="members_fragment"),
    path("<slug:slug>/members/<int:user_id>/remove/", inbox.remove_member, name="remove_member"),
    path("<slug:slug>/", views.chatroom, name="chatroom"),
]
