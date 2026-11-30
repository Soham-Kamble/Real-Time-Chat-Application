from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView

urlpatterns = [
    path("", RedirectView.as_view(pattern_name="index"), name="home"),
    path("admin/", admin.site.urls),
    path("rooms/", include("chatapp.urls")),
    path("users/", include("users.urls")),
]
