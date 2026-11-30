from django.urls import path

from .consumers import ChatConsumer

websocket_urlpatterns = [
    path("ws/<slug:slug>/", ChatConsumer.as_asgi(), name="chat_socket"),
]
