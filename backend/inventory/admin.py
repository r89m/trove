from django import forms
from django.contrib import admin
from django.core.exceptions import ValidationError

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


class LocationForm(forms.ModelForm):
    class Meta:
        model = Location
        fields = "__all__"

    def clean(self):
        data = super().clean()
        # Checked against the stored grid, which is what the slot positions currently follow.
        if self.instance.pk and not self.errors:
            stored = Location.objects.get(pk=self.instance.pk)
            try:
                stored.grid_moves(data.get("grid_columns"), data.get("grid_rows"))
            except ValidationError as e:
                self.add_error(None, e)
        return data


@admin.register(Location)
class LocationAdmin(admin.ModelAdmin):
    form = LocationForm
    list_display = ("path", "code", "kind", "position", "grid_columns", "grid_rows", "behind")
    fields = (
        "code", "name", "kind", "parent", "position", "grid_columns", "grid_rows", "behind", "default_label_template"
    )
    readonly_fields = ("code",)
    list_filter = ("kind",)
    search_fields = ("name", "items__name")
    inlines = [ItemInline, PhotoInline]

    def save_model(self, request, obj, form, change):
        if change:
            # Keep every slot in its row and column when the grid is resized.
            Location.objects.get(pk=obj.pk).set_grid(obj.grid_columns, obj.grid_rows)
        super().save_model(request, obj, form, change)


@admin.register(Box)
class BoxAdmin(admin.ModelAdmin):
    list_display = ("name", "code", "location", "position", "last_verified_at")
    search_fields = ("name", "code", "description", "items__name")
    readonly_fields = ("code",)
    inlines = [ItemInline, PhotoInline]


@admin.register(LabelTemplate)
class LabelTemplateAdmin(admin.ModelAdmin):
    list_display = (
        "name", "slug", "page_width_mm", "page_height_mm", "label_width_mm", "label_height_mm", "designed", "qr_glyph"
    )
    prepopulated_fields = {"slug": ("name",)}

    @admin.display(boolean=True, description="Designed in the app")
    def designed(self, obj):
        return obj.layout is not None

    def get_readonly_fields(self, request, obj=None):
        # A design's HTML and CSS are generated from its layout on every save.
        if obj is not None and obj.layout is not None:
            return ("updated_at", "html", "css")
        return ("updated_at",)


@admin.register(ShareLink)
class ShareLinkAdmin(admin.ModelAdmin):
    list_display = ("__str__", "box", "note", "created_by", "created_at", "expires_at")
    readonly_fields = ("token",)


@admin.register(MoveEvent)
class MoveEventAdmin(admin.ModelAdmin):
    list_display = ("box", "from_path", "to_path", "moved_by", "moved_at")
