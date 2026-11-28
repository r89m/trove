from django.contrib import admin
from django.urls import path

from inventory import views
from inventory.api import api

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/", api.urls),
    path("s/<str:token>/", views.share_page, name="share"),
    path("s/<str:token>/photo/<int:photo_id>/", views.share_photo, name="share-photo"),
]
