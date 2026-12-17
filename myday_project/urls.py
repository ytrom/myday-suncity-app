from django.urls import include, path

urlpatterns = [
    path("", include("core.urls")),
]

handler500 = "core.errors.server_error"
