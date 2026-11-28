from django.contrib import admin

from .models import Box, Item, LabelTemplate, Location, MoveEvent, Photo, ShareLink


# The owner (box or location) is the page the inline sits on, so the other one is left out.
class ItemInline(admin.TabularInline):
    model = Item
    fields = ("name", "quantity", "notes")
    extra = 0


class PhotoInline(admin.TabularInline):
    model = Photo
    fields = ("image", "caption")
    extra = 0


@admin.register(Location)
class LocationAdmin(admin.ModelAdmin):
    list_display = ("path", "code", "kind", "position")
    fields = ("code", "name", "kind", "parent", "position")
    readonly_fields = ("code",)
    list_filter = ("kind",)
    search_fields = ("name", "items__name")
    inlines = [ItemInline, PhotoInline]


@admin.register(Box)
class BoxAdmin(admin.ModelAdmin):
    list_display = ("name", "code", "location", "position", "last_verified_at")
    search_fields = ("name", "code", "description", "items__name")
    readonly_fields = ("code",)
    inlines = [ItemInline, PhotoInline]


@admin.register(LabelTemplate)
class LabelTemplateAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "page_width_mm", "page_height_mm", "label_width_mm", "label_height_mm")
    prepopulated_fields = {"slug": ("name",)}


@admin.register(ShareLink)
class ShareLinkAdmin(admin.ModelAdmin):
    list_display = ("__str__", "box", "note", "created_by", "created_at", "expires_at")
    readonly_fields = ("token",)


@admin.register(MoveEvent)
class MoveEventAdmin(admin.ModelAdmin):
    list_display = ("box", "from_path", "to_path", "moved_by", "moved_at")
