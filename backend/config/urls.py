from django.contrib import admin
from django.urls import path, re_path

from inventory import mcp, views
from inventory.api import api

urlpatterns = [
    path("admin/", admin.site.urls),
    # Before the API: MCP clients POST here, with or without a trailing slash (no redirect).
    re_path(r"^api/mcp/?$", mcp.endpoint, name="mcp"),
    path("api/", api.urls),
    path("s/<str:token>/", views.share_page, name="share"),
    path("s/<str:token>/photo/<int:photo_id>/", views.share_photo, name="share-photo"),
]
