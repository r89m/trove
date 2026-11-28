"""Server-rendered pages for secret share links, plus protected file serving."""
from django.conf import settings
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import render
from django.utils import timezone

from .models import Box, Photo, ShareLink


def serve_protected(field_file) -> HttpResponse:
    """Send an uploaded file. The caller must already have authorised the request."""
    if settings.X_ACCEL_PREFIX:
        response = HttpResponse()
        response["X-Accel-Redirect"] = f"{settings.X_ACCEL_PREFIX}/{field_file.name}"
        del response["Content-Type"]  # let nginx set it from the file
    else:
        response = FileResponse(field_file.open("rb"))
    response["Cache-Control"] = "private, max-age=86400"
    return response


def _get_share(token: str) -> ShareLink:
    share = (
        ShareLink.objects.filter(token=token)
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now()))
        .first()
    )
    if share is None:
        raise Http404
    return share


def share_page(request, token: str):
    share = _get_share(token)
    boxes = Box.objects.select_related("location__parent__parent").prefetch_related("items", "photos")
    if share.box_id:
        boxes = boxes.filter(pk=share.box_id)
    q = request.GET.get("q", "").strip()
    if q:
        boxes = boxes.filter(
            Q(name__icontains=q) | Q(description__icontains=q) | Q(items__name__icontains=q)
        ).distinct()
    response = render(
        request, "inventory/share.html", {"share": share, "boxes": boxes, "q": q}
    )
    response["Referrer-Policy"] = "no-referrer"
    response["X-Robots-Tag"] = "noindex"
    return response


def share_photo(request, token: str, photo_id: int):
    share = _get_share(token)
    photos = Photo.objects.filter(pk=photo_id)
    if share.box_id:
        photos = photos.filter(box_id=share.box_id)
    photo = photos.first()
    if photo is None:
        raise Http404
    return serve_protected(photo.image)
