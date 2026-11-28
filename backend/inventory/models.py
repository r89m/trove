import secrets

from django.conf import settings
from django.db import models

# Codes are printed on labels and sometimes typed by hand, so:
# - no vowels (or Y), which keeps random codes from spelling words, offensive ones included;
# - no 0, 1 or L, which are easily misread.
CODE_ALPHABET = "23456789BCDFGHJKMNPQRSTVWXZ"


def new_box_code() -> str:
    """A short permanent code, used for boxes and locations alike."""
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(5))


def new_share_token() -> str:
    return secrets.token_urlsafe(24)


# Siblings are listed in physical order: numbered slots first, the rest by name.
BY_POSITION = [models.F("position").asc(nulls_last=True), "name"]


class Location(models.Model):
    """A fixed place: room > unit > drawer or shelf > ... Boxes are what can be picked up and moved.

    A location can hold boxes, and can also hold items and photos directly (a fixed drawer).
    """

    class Kind(models.TextChoices):
        ROOM = "room", "Room"
        UNIT = "unit", "Unit"
        DRAWER = "drawer", "Drawer"
        SHELF = "shelf", "Shelf"
        OTHER = "other", "Other"

    # Like a box's code: permanent, so a link or label for this location never goes stale.
    code = models.CharField(max_length=8, unique=True, default=new_box_code, editable=False)
    name = models.CharField(max_length=100)
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.ROOM)
    parent = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="children"
    )
    # Physical order among its siblings (drawer 1, 2, 3 from the top), printed on its label.
    position = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        ordering = BY_POSITION

    def __str__(self) -> str:
        return self.path

    @property
    def path(self) -> str:
        parts, node, seen = [], self, set()
        while node is not None and node.pk not in seen:
            seen.add(node.pk)
            parts.append(node.name)
            node = node.parent
        return " › ".join(reversed(parts))

    @property
    def url(self) -> str:
        return f"{settings.PUBLIC_URL}/location/{self.code}"

    def descendant_ids(self) -> list[int]:
        ids, frontier = [self.pk], [self.pk]
        while frontier:
            frontier = list(
                Location.objects.filter(parent_id__in=frontier).values_list("pk", flat=True)
            )
            ids.extend(frontier)
        return ids


class Box(models.Model):
    # The code is what the QR label encodes. It never changes, so labels never need reprinting.
    code = models.CharField(max_length=8, unique=True, default=new_box_code, editable=False)
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    location = models.ForeignKey(
        Location, null=True, blank=True, on_delete=models.SET_NULL, related_name="boxes"
    )
    # Its slot in that location, so a removable drawer taken out can be put back in the right place.
    # Only meaningful in its current location, so it is cleared when the box moves elsewhere.
    position = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    last_verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "boxes"

    def __str__(self) -> str:
        return f"{self.name} ({self.code})"

    @property
    def url(self) -> str:
        return f"{settings.PUBLIC_URL}/box/{self.code}"


# Exactly one of a box or a location: a fixed drawer or shelf has contents of its own.
def _in_box_or_location(name: str) -> models.CheckConstraint:
    return models.CheckConstraint(
        condition=models.Q(box__isnull=False, location__isnull=True)
        | models.Q(box__isnull=True, location__isnull=False),
        name=name,
    )


class Item(models.Model):
    box = models.ForeignKey(Box, null=True, blank=True, on_delete=models.CASCADE, related_name="items")
    location = models.ForeignKey(
        Location, null=True, blank=True, on_delete=models.CASCADE, related_name="items"
    )
    name = models.CharField(max_length=200)
    quantity = models.PositiveIntegerField(default=1)
    notes = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["name"]
        constraints = [_in_box_or_location("item_in_box_or_location")]

    def __str__(self) -> str:
        return self.name


class Photo(models.Model):
    box = models.ForeignKey(Box, null=True, blank=True, on_delete=models.CASCADE, related_name="photos")
    location = models.ForeignKey(
        Location, null=True, blank=True, on_delete=models.CASCADE, related_name="photos"
    )
    image = models.ImageField(upload_to="photos/%Y/%m/")
    caption = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [_in_box_or_location("photo_in_box_or_location")]


class MoveEvent(models.Model):
    box = models.ForeignKey(Box, on_delete=models.CASCADE, related_name="moves")
    from_location = models.ForeignKey(
        Location, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    to_location = models.ForeignKey(
        Location, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    # Location names at the time, so history survives a location being renamed or deleted.
    from_path = models.CharField(max_length=500, blank=True)
    to_path = models.CharField(max_length=500, blank=True)
    moved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    moved_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-moved_at"]


class ShareLink(models.Model):
    """A secret read-only link. With no box it covers the whole house."""

    token = models.CharField(max_length=64, unique=True, default=new_share_token, editable=False)
    box = models.ForeignKey(Box, null=True, blank=True, on_delete=models.CASCADE, related_name="shares")
    note = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def url(self) -> str:
        return f"{settings.PUBLIC_URL}/s/{self.token}/"


class LabelTemplate(models.Model):
    """One label design for one stock size.

    `html` is a Django template rendered once per label with: name, description, code,
    location (where the thing is), url, qr (an image URL), and the thing's slot in its parent:
    position (a number, or None when it has no slot), position_in (where the slot is: the
    parent's name, plus the grandparent's when the parent is part of a unit or room, e.g.
    "Tool unit › Back") and position_text (e.g. "Slot 3 in Tool unit", or "" when there is no slot). Boxes and
    locations both use it.
    A page holds as many labels as fit, so small labels tile onto a larger sheet for cutting.
    """

    slug = models.SlugField(unique=True)
    name = models.CharField(max_length=100)
    page_width_mm = models.DecimalField(max_digits=6, decimal_places=1)
    page_height_mm = models.DecimalField(max_digits=6, decimal_places=1)
    label_width_mm = models.DecimalField(max_digits=6, decimal_places=1)
    label_height_mm = models.DecimalField(max_digits=6, decimal_places=1)
    html = models.TextField()
    css = models.TextField(blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    @property
    def per_page(self) -> int:
        cols = int(self.page_width_mm // self.label_width_mm)
        rows = int(self.page_height_mm // self.label_height_mm)
        return max(1, cols * rows)
