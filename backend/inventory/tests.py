import base64
from datetime import timedelta
import hashlib
import json
import re
import tempfile
from io import BytesIO, StringIO
from pathlib import Path
from unittest import mock
from urllib.parse import quote

from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.db import IntegrityError, transaction
from unittest import skipUnless

from django.utils import timezone
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase, override_settings
from PIL import Image
from segno import consts as qr_consts

from . import qr, search
from .labels import Label, box_label, label_status, location_label, qr_data_uri, render_label_html
from .management.commands.seed_label_templates import TEMPLATES
from .models import (
    AccessToken, Box, Embedding, Item, LabelBatchEntry, LabelPrint, LabelTemplate, Location, MoveEvent, Photo, ShareLink, grid_cell, grid_ref, things_behind,
)


def post(client, url, data=None):
    return client.post(url, json.dumps(data or {}), content_type="application/json")


def patch(client, url, data):
    return client.patch(url, json.dumps(data), content_type="application/json")


def image_upload():
    buf = BytesIO()
    Image.new("RGB", (300, 200), "red").save(buf, "PNG")
    buf.seek(0)
    buf.name = "p.png"
    return buf


class ApiTests(TestCase):
    def setUp(self):
        self.client = Client()
        get_user_model().objects.create_user("sam", password="correct horse battery")
        self.client.login(username="sam", password="correct horse battery")
        self.garage = Location.objects.create(name="Garage")
        self.shelf = Location.objects.create(name="Shelf A", kind="unit", parent=self.garage)

    def test_requires_login(self):
        self.assertEqual(Client().get("/api/boxes").status_code, 401)

    def test_setup_only_works_with_no_users(self):
        r = post(Client(), "/api/auth/setup", {"username": "x", "password": "long enough pw 1"})
        self.assertEqual(r.status_code, 403)

    def test_box_lifecycle_move_and_search(self):
        r = post(self.client, "/api/boxes", {"name": "Craft kit", "location_id": self.shelf.id})
        self.assertEqual(r.status_code, 200, r.content)
        code = r.json()["code"]
        self.assertEqual(r.json()["location_path"], "Garage › Shelf A")

        post(self.client, f"/api/boxes/{code}/items", {"name": "Scissors"})
        post(self.client, "/api/boxes", {"name": "Cables"})

        found = self.client.get("/api/search?q=scissors").json()
        self.assertEqual([b["code"] for b in found], [code])
        self.assertEqual(found[0]["matched_items"], ["Scissors"])

        # Everything under the garage, including boxes on its shelves.
        in_garage = self.client.get(f"/api/boxes?location_id={self.garage.id}").json()
        self.assertEqual([b["code"] for b in in_garage], [code])

        r = post(self.client, f"/api/boxes/{code}/move", {"location_id": self.garage.id})
        moves = r.json()["moves"]
        self.assertEqual(r.json()["location_path"], "Garage")
        self.assertEqual((moves[0]["from_path"], moves[0]["to_path"]), ("Garage › Shelf A", "Garage"))
        self.assertEqual(len(moves), 2)

    def test_direct_links_for_boxes_and_locations(self):
        box = Box.objects.create(name="B", location=self.shelf)
        self.assertEqual(box.url, f"http://localhost:4200/box/{box.code}")
        r = self.client.get(f"/api/locations/code/{self.shelf.code.lower()}")
        self.assertEqual(r.json()["path"], "Garage › Shelf A")
        self.assertEqual(r.json()["url"], f"http://localhost:4200/location/{self.shelf.code}")
        self.assertEqual(self.client.get("/api/locations/code/NOPE").status_code, 404)

    def test_location_cannot_move_inside_itself(self):
        r = self.client.put(
            f"/api/locations/{self.garage.id}",
            json.dumps({"name": "Garage", "kind": "room", "parent_id": self.shelf.id}),
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 400)

    def test_location_with_contents_cannot_be_deleted(self):
        self.assertEqual(self.client.delete(f"/api/locations/{self.garage.id}").status_code, 409)
        Box.objects.create(name="B", location=self.shelf)
        self.assertEqual(self.client.delete(f"/api/locations/{self.shelf.id}").status_code, 409)

    @override_settings(MEDIA_ROOT=tempfile.mkdtemp())
    def test_photo_upload_and_share_link_scope(self):
        box = Box.objects.create(name="Shared")
        other = Box.objects.create(name="Private")
        buf = BytesIO()
        Image.new("RGB", (3000, 1500), "red").save(buf, "PNG")
        buf.seek(0)
        buf.name = "p.png"
        r = self.client.post(f"/api/boxes/{box.code}/photos", {"image": buf})
        self.assertEqual(r.status_code, 200, r.content)
        photo_id = r.json()["id"]
        other_photo = other.photos.create(image="photos/none.jpg")

        anon = Client()
        self.assertEqual(anon.get(f"/api/photos/{photo_id}/file").status_code, 401)

        share = post(self.client, "/api/shares", {"box_code": box.code}).json()
        token = share["url"].rstrip("/").rsplit("/", 1)[1]
        page = anon.get(f"/s/{token}/")
        self.assertContains(page, "Shared")
        self.assertNotContains(page, "Private")
        self.assertEqual(anon.get(f"/s/{token}/photo/{photo_id}/").status_code, 200)
        self.assertEqual(anon.get(f"/s/{token}/photo/{other_photo.id}/").status_code, 404)

        ShareLink.objects.all().delete()
        self.assertEqual(anon.get(f"/s/{token}/").status_code, 404)


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class LocationContentsTests(TestCase):
    """Fixed drawers and shelves hold contents themselves; removable drawers are boxes with a slot."""

    def setUp(self):
        self.client = Client()
        get_user_model().objects.create_user("sam", password="correct horse battery")
        self.client.login(username="sam", password="correct horse battery")
        self.unit = Location.objects.create(name="Desk unit", kind="unit")
        self.drawer = Location.objects.create(name="Drawer 2", kind="drawer", parent=self.unit, position=2)

    def test_item_and_photo_belong_to_exactly_one_owner(self):
        box = Box.objects.create(name="B")
        for model, extra in ((Item, {"name": "x"}), (Photo, {"image": "photos/x.jpg"})):
            with self.subTest(model=model.__name__):
                for owners in ({}, {"box": box, "location": self.drawer}):
                    with self.assertRaises(IntegrityError), transaction.atomic():
                        model.objects.create(**owners, **extra)
                model.objects.create(box=box, **extra)
                model.objects.create(location=self.drawer, **extra)

    def test_location_contents_and_photos(self):
        r = post(self.client, f"/api/locations/code/{self.drawer.code}/items", {"name": "Scissors"})
        self.assertEqual(r.status_code, 200, r.content)
        item_id = r.json()["id"]
        r = self.client.post(f"/api/locations/code/{self.drawer.code}/photos", {"image": image_upload()})
        self.assertEqual(r.status_code, 200, r.content)
        photo_id = r.json()["id"]
        self.assertEqual(self.client.get(f"/api/photos/{photo_id}/file").status_code, 200)
        self.assertEqual(Client().get(f"/api/photos/{photo_id}/file").status_code, 401)

        detail = self.client.get(f"/api/locations/code/{self.drawer.code}").json()
        self.assertEqual([i["name"] for i in detail["items"]], ["Scissors"])
        self.assertEqual([p["id"] for p in detail["photos"]], [photo_id])

        self.assertEqual(self.client.delete(f"/api/items/{item_id}").status_code, 204)
        self.assertEqual(self.client.delete(f"/api/photos/{photo_id}").status_code, 204)
        self.assertEqual(self.client.get(f"/api/locations/code/{self.drawer.code}").json()["items"], [])

    def test_deleting_a_location_deletes_its_photo_files(self):
        r = self.client.post(f"/api/locations/code/{self.drawer.code}/photos", {"image": image_upload()})
        storage = Photo.objects.get(pk=r.json()["id"]).image.storage
        name = Photo.objects.get(pk=r.json()["id"]).image.name
        self.assertTrue(storage.exists(name))
        # The unit still has the drawer in it, so it cannot go yet.
        self.assertEqual(self.client.delete(f"/api/locations/{self.unit.id}").status_code, 409)
        self.assertEqual(self.client.delete(f"/api/locations/{self.drawer.id}").status_code, 204)
        self.assertFalse(storage.exists(name))
        self.assertFalse(Photo.objects.exists())

    def _photos(self, owner_url, n):
        ids = []
        for _ in range(n):
            r = self.client.post(f"{owner_url}/photos", {"image": image_upload()})
            self.assertEqual(r.status_code, 200, r.content)
            ids.append(r.json()["id"])
        return ids

    def test_replacing_a_photo_keeps_its_place_and_caption_and_removes_the_old_file(self):
        for owner_url in (f"/api/boxes/{Box.objects.create(name='B').code}", f"/api/locations/code/{self.drawer.code}"):
            with self.subTest(owner_url):
                first, second, third = self._photos(owner_url, 3)
                Photo.objects.filter(pk=first).update(caption="Before the clear-out")
                old = Photo.objects.get(pk=first)
                storage, old_name = old.image.storage, old.image.name
                self.assertEqual(Client().post(f"/api/photos/{first}/replace", {"image": image_upload()}).status_code, 401)

                buf = BytesIO()
                Image.new("RGB", (3000, 1000), "blue").save(buf, "PNG")
                buf.seek(0)
                buf.name = "new.png"
                r = self.client.post(f"/api/photos/{first}/replace", {"image": buf})
                self.assertEqual(r.status_code, 200, r.content)
                new = r.json()
                self.assertNotEqual(new["id"], first)
                self.assertEqual(new["url"], f"/api/photos/{new['id']}/file")
                self.assertEqual(new["caption"], "Before the clear-out")

                photos = self.client.get(owner_url).json()["photos"]
                self.assertEqual([p["id"] for p in photos], [new["id"], second, third])
                self.assertFalse(Photo.objects.filter(pk=first).exists())
                self.assertFalse(storage.exists(old_name))
                replaced = Photo.objects.get(pk=new["id"])
                self.assertTrue(storage.exists(replaced.image.name))
                with Image.open(replaced.image.path) as img:  # processed like an upload
                    self.assertEqual((img.format, max(img.size)), ("JPEG", 2000))
                self.assertEqual(self.client.get(f"/api/photos/{first}/file").status_code, 404)
                self.assertEqual(self.client.get(new["url"]).status_code, 200)

    def test_replacing_with_something_that_is_not_an_image_changes_nothing(self):
        (photo_id,) = self._photos(f"/api/locations/code/{self.drawer.code}", 1)
        photo = Photo.objects.get(pk=photo_id)
        files_before = sorted(photo.image.storage.listdir(photo.image.name.rsplit("/", 1)[0])[1])
        junk = BytesIO(b"not an image")
        junk.name = "notes.txt"
        r = self.client.post(f"/api/photos/{photo_id}/replace", {"image": junk})
        self.assertEqual(r.status_code, 400)
        self.assertIn("could not be read as an image", r.json()["detail"])
        self.assertEqual(list(Photo.objects.values_list("id", "image")), [(photo_id, photo.image.name)])
        self.assertTrue(photo.image.storage.exists(photo.image.name))
        self.assertEqual(sorted(photo.image.storage.listdir(photo.image.name.rsplit("/", 1)[0])[1]), files_before)
        self.assertEqual(self.client.post("/api/photos/999999/replace", {"image": image_upload()}).status_code, 404)

    def test_search_finds_a_drawer_by_its_contents(self):
        Item.objects.create(location=self.drawer, name="Scissors")
        Item.objects.create(location=self.drawer, name="Tape")
        Location.objects.create(name="Scissor rack", parent=self.unit)
        box = Box.objects.create(name="Craft box", location=self.unit)
        Item.objects.create(box=box, name="Big scissors")

        found = self.client.get("/api/search?q=scissor").json()
        self.assertEqual(
            sorted((l["type"], l["name"], l["location_path"], l["matched_items"]) for l in found),
            [
                ("box", "Craft box", "Desk unit", ["Big scissors"]),
                ("location", "Drawer 2", "Desk unit", ["Scissors"]),
                ("location", "Scissor rack", "Desk unit", []),
            ],
        )
        self.assertEqual(self.client.get("/api/search?q=%20").json(), [])

    def test_overview_lists_slots_in_physical_order(self):
        Location.objects.create(name="Drawer 1", kind="drawer", parent=self.unit, position=1)
        Location.objects.create(name="Top shelf", kind="shelf", parent=self.unit)
        removable = Box.objects.create(name="Removable drawer", location=self.unit, position=3)
        Box.objects.create(name="Bits", location=self.drawer)
        Box.objects.create(name="A loose box", location=self.unit)
        for n in range(5):
            Item.objects.create(location=self.drawer, name=f"Thing {n}")
        Item.objects.create(box=removable, name="Fuses")

        slots = self.client.get(f"/api/locations/code/{self.unit.code}").json()["slots"]
        self.assertEqual(
            [(s["type"], s["name"], s["position"]) for s in slots],
            [
                ("location", "Drawer 1", 1),
                ("location", "Drawer 2", 2),
                ("box", "Removable drawer", 3),
                ("box", "A loose box", None),
                ("location", "Top shelf", None),
            ],
        )
        drawer = slots[1]
        self.assertEqual((drawer["kind"], drawer["box_count"], drawer["item_count"]), ("drawer", 1, 5))
        self.assertEqual(drawer["item_names"], ["Thing 0", "Thing 1", "Thing 2"])
        self.assertEqual((slots[2]["item_names"], slots[2]["box_count"], slots[2]["kind"]), (["Fuses"], None, None))

    def test_unit_with_front_and_back_rows(self):
        tool = Location.objects.create(name="Tool unit", kind="unit")
        front = Location.objects.create(name="Front", kind="other", parent=tool, position=1)
        back = Location.objects.create(name="Back", kind="other", parent=tool, position=2)
        for name, position in (("Saw blades", 2), ("Screws", 1), ("Spare", None)):
            Box.objects.create(name=name, location=back, position=position)
        Box.objects.create(name="Glue", location=front, position=1)

        slots = self.client.get(f"/api/locations/code/{tool.code}").json()["slots"]
        self.assertEqual([(s["name"], s["box_count"]) for s in slots], [("Front", 1), ("Back", 3)])
        slots = self.client.get(f"/api/locations/code/{back.code}").json()["slots"]
        self.assertEqual([(s["name"], s["position"]) for s in slots], [("Screws", 1), ("Saw blades", 2), ("Spare", None)])

    def test_setting_slot_positions(self):
        box = Box.objects.create(name="Removable", location=self.unit)
        r = post(
            self.client,
            f"/api/locations/code/{self.unit.code}/positions",
            [{"type": "box", "code": box.code, "position": 1}, {"type": "location", "code": self.drawer.code, "position": None}],
        )
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual([(s["name"], s["position"]) for s in r.json()["slots"]], [("Removable", 1), ("Drawer 2", None)])
        elsewhere = Box.objects.create(name="Elsewhere")
        r = post(self.client, f"/api/locations/code/{self.unit.code}/positions", [{"type": "box", "code": elsewhere.code, "position": 2}])
        self.assertEqual(r.status_code, 400)
        r = post(self.client, f"/api/locations/code/{self.unit.code}/positions", [{"type": "box", "code": box.code, "position": 0}])
        self.assertEqual(r.status_code, 422)

    def test_box_position_is_set_cleared_and_dropped_on_move(self):
        r = post(self.client, "/api/boxes", {"name": "Removable", "location_id": self.unit.id, "position": 3})
        code = r.json()["code"]
        self.assertEqual(r.json()["position"], 3)
        self.assertEqual(post(self.client, "/api/boxes", {"name": "x", "position": 3}).status_code, 400)

        # Leaving the position out of a patch keeps it; null clears it.
        self.assertEqual(patch(self.client, f"/api/boxes/{code}", {"name": "Fuse drawer"}).json()["position"], 3)
        self.assertIsNone(patch(self.client, f"/api/boxes/{code}", {"position": None}).json()["position"])
        self.assertEqual(patch(self.client, f"/api/boxes/{code}", {"position": 4}).json()["position"], 4)

        # Moving to the same place keeps the slot; moving elsewhere clears it.
        self.assertEqual(post(self.client, f"/api/boxes/{code}/move", {"location_id": self.unit.id}).json()["position"], 4)
        self.assertIsNone(post(self.client, f"/api/boxes/{code}/move", {"location_id": self.drawer.id}).json()["position"])
        post(self.client, f"/api/boxes/{code}/move", {"location_id": None})
        self.assertEqual(patch(self.client, f"/api/boxes/{code}", {"position": 1}).status_code, 400)

    def test_locations_list_in_tree_order_by_position(self):
        Location.objects.create(name="Drawer 1", kind="drawer", parent=self.unit, position=1)
        Location.objects.create(name="A shelf", kind="shelf", parent=self.unit)
        Location.objects.create(name="Attic")
        paths = [l["path"] for l in self.client.get("/api/locations").json()]
        self.assertEqual(
            paths, ["Attic", "Desk unit", "Desk unit › Drawer 1", "Desk unit › Drawer 2", "Desk unit › A shelf"]
        )

    def test_box_share_link_does_not_expose_location_photos(self):
        box = Box.objects.create(name="Shared", location=self.drawer)
        box_photo = self.client.post(f"/api/boxes/{box.code}/photos", {"image": image_upload()}).json()["id"]
        drawer_photo = self.client.post(
            f"/api/locations/code/{self.drawer.code}/photos", {"image": image_upload()}
        ).json()["id"]
        token = post(self.client, "/api/shares", {"box_code": box.code}).json()["url"].rstrip("/").rsplit("/", 1)[1]
        anon = Client()
        self.assertEqual(anon.get(f"/s/{token}/photo/{box_photo}/").status_code, 200)
        self.assertEqual(anon.get(f"/s/{token}/photo/{drawer_photo}/").status_code, 404)
        self.assertNotContains(anon.get(f"/s/{token}/"), f"/photo/{drawer_photo}/")


class LabelTests(TestCase):
    def test_labels_tile_onto_pages_and_escape_names(self):
        template = LabelTemplate.objects.create(
            slug="t", name="t", page_width_mm=100, page_height_mm=150,
            label_width_mm=100, label_height_mm=50,
            html='<b>{{ name }}</b> {{ code }} <i>{{ description }}</i><img src="{{ qr }}">',
        )
        self.assertEqual(template.per_page, 3)
        boxes = [Box.objects.create(name=f"<i>Box {n}") for n in range(4)]
        html = render_label_html(template, [box_label(b) for b in boxes])
        self.assertEqual(html.count('class="page"'), 2)
        self.assertEqual(html.count('class="label"'), 4)
        self.assertIn("&lt;i&gt;Box 0", html)
        self.assertIn("data:image/svg+xml", html)

    def test_location_labels_use_the_same_templates(self):
        template = LabelTemplate.objects.create(
            slug="t", name="t", page_width_mm=100, page_height_mm=150,
            label_width_mm=100, label_height_mm=150,
            html="<b>{{ name }}</b> {{ code }} <i>{{ description }}</i>",
        )
        garage = Location.objects.create(name="Garage")
        shelf = Location.objects.create(name="Shelf A", parent=garage)
        html = render_label_html(template, [location_label(shelf)])
        self.assertIn(f"<b>Shelf A</b> {shelf.code} <i>Garage</i>", html)

    def test_labels_carry_the_slot_in_the_parent(self):
        unit = Location.objects.create(name="Tool unit", kind="unit")
        drawer = Location.objects.create(name="Drawer", kind="drawer", parent=unit, position=2)
        slotted = box_label(Box.objects.create(name="Fuses", location=unit, position=3))
        self.assertEqual((slotted.position, slotted.position_in), ("3", "Tool unit"))
        self.assertEqual(slotted.position_text, "Slot 3 in Tool unit")
        self.assertEqual(location_label(drawer).position_text, "Slot 2 in Tool unit")
        # In a unit with two depths, "Back 3" alone would be ambiguous once the drawer is out.
        back = Location.objects.create(name="Back", parent=unit, kind="other", position=2)
        deep = box_label(Box.objects.create(name="Screws", location=back, position=3))
        self.assertEqual((deep.position, deep.position_in), ("3", "Tool unit › Back"))
        # The place's own name, without the path to it.
        self.assertEqual((deep.location, deep.location_name), ("Tool unit › Back", "Back"))
        self.assertEqual(location_label(back).location_name, "Tool unit")
        self.assertEqual(location_label(unit).location_name, "")
        self.assertEqual(box_label(Box.objects.create(name="Nowhere")).location_name, "")
        self.assertEqual(location_label(back).position_in, "Tool unit")
        loose = box_label(Box.objects.create(name="Loose", location=unit))
        self.assertEqual((loose.position, loose.position_text), (None, ""))

        for slug, _, pw, ph, lw, lh, html, css in TEMPLATES:
            with self.subTest(template=slug):
                template = LabelTemplate(
                    slug=slug, name=slug, page_width_mm=pw, page_height_mm=ph,
                    label_width_mm=lw, label_height_mm=lh, html=html, css=css,
                )
                out = render_label_html(template, [slotted])
                self.assertIn('class="n">3<', out)
                self.assertIn("Tool unit › Back", render_label_html(template, [deep]))
                self.assertNotIn('class="n"', render_label_html(template, [loose]))

    def test_codes_never_contain_vowels(self):
        codes = "".join(Box.objects.create(name="b").code for _ in range(200))
        self.assertFalse(set(codes) & set("AEIOUY01L"))


def put(client, url, data):
    return client.put(url, json.dumps(data), content_type="application/json")


def builtin(slug: str) -> LabelTemplate:
    for s, name, pw, ph, lw, lh, html, css in TEMPLATES:
        if s == slug:
            return LabelTemplate(
                slug=s, name=name, page_width_mm=pw, page_height_mm=ph,
                label_width_mm=lw, label_height_mm=lh, html=html, css=css,
            )
    raise KeyError(slug)


class NumberedLocationsTests(TestCase):
    """"Add N shelves / drawers": several ordinary child locations, named and numbered in one step."""

    def setUp(self):
        self.client = Client()
        get_user_model().objects.create_user("sam", password="correct horse battery")
        self.client.login(username="sam", password="correct horse battery")
        self.unit = Location.objects.create(name="Bookcase", kind="unit")

    def add(self, location=None, **body):
        return post(self.client, f"/api/locations/code/{(location or self.unit).code}/numbered", body)

    def test_adds_named_numbered_locations_in_their_slots(self):
        r = self.add(stem="  Shelf ", count=3, kind="shelf")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual([(l["name"], l["position"], l["kind"]) for l in r.json()],
                         [("Shelf 1", 1, "shelf"), ("Shelf 2", 2, "shelf"), ("Shelf 3", 3, "shelf")])
        shelves = list(self.unit.children.all())
        self.assertEqual([s.name for s in shelves], ["Shelf 1", "Shelf 2", "Shelf 3"])
        self.assertEqual(len({s.code for s in shelves}), 3)
        self.assertEqual(shelves[0].path, "Bookcase › Shelf 1")
        # They are listed like any other child, in slot order.
        slots = self.client.get(f"/api/locations/code/{self.unit.code}").json()["slots"]
        self.assertEqual([(s["type"], s["name"]) for s in slots], [("location", f"Shelf {n}") for n in (1, 2, 3)])

    def test_starts_at_a_number_and_can_leave_slots_empty(self):
        Location.objects.create(name="Drawer 1", kind="drawer", parent=self.unit, position=1)
        r = self.add(stem="Drawer", count=2, start=2, kind="drawer", number_slots=False)
        self.assertEqual([(l["name"], l["position"]) for l in r.json()], [("Drawer 2", None), ("Drawer 3", None)])

    def test_grid_cells_follow_the_numbers(self):
        self.unit.grid_columns, self.unit.grid_rows = 1, 4
        self.unit.save()
        r = self.add(stem="Drawer", count=4, kind="drawer")
        self.assertEqual([l["grid_ref"] for l in r.json()], ["A1", "A2", "A3", "A4"])

    def test_all_or_none(self):
        self.unit.grid_columns, self.unit.grid_rows = 2, 2
        self.unit.save()
        # Drawer 5 would be outside the 2 × 2 grid, so not even Drawer 3 and 4 are added.
        r = self.add(stem="Drawer", count=3, start=3)
        self.assertEqual(r.status_code, 400)
        self.assertIn("no slot 5", r.json()["detail"])
        self.assertFalse(self.unit.children.exists())

    def test_refuses_bad_requests(self):
        for body, status in (
            ({"stem": "   ", "count": 2}, 400),
            ({"stem": "Shelf", "count": 0}, 422),
            ({"stem": "Shelf", "count": 51}, 422),
            ({"stem": "Shelf", "count": 2, "start": 0}, 422),
            ({"stem": "Shelf", "count": 2, "kind": "cupboard"}, 422),
            ({"stem": "x" * 98, "count": 10}, 400),  # "x…x 10" is 101 characters
        ):
            with self.subTest(body=body):
                self.assertEqual(self.add(**body).status_code, status)
        self.assertFalse(self.unit.children.exists())
        self.assertEqual(post(self.client, "/api/locations/code/NOPE/numbered", {"stem": "S", "count": 1}).status_code, 404)
        self.assertEqual(
            post(Client(), f"/api/locations/code/{self.unit.code}/numbered", {"stem": "S", "count": 1}).status_code, 401
        )

    def test_up_to_the_limit(self):
        r = self.add(stem="Box space", count=50)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()[-1]["name"], "Box space 50")
        self.assertEqual(r.json()[-1]["kind"], "other")


class SeveralBoxesTests(TestCase):
    """"Add several boxes": ordinary boxes in one location, one per name, optionally in the free slots."""

    def setUp(self):
        self.client = Client()
        self.user = get_user_model().objects.create_user("sam", password="correct horse battery")
        self.client.login(username="sam", password="correct horse battery")
        self.rack = Location.objects.create(name="Rack", kind="unit")

    def add(self, names, location=None, **body):
        return post(self.client, f"/api/locations/code/{(location or self.rack).code}/boxes", {"names": names, **body})

    def test_adds_boxes_by_name_unplaced(self):
        r = self.add(["  Tins ", "", "   ", "Cables\t", "Wrapping  paper"])
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual([(b["name"], b["position"], b["location_path"]) for b in r.json()],
                         [("Tins", None, "Rack"), ("Cables", None, "Rack"), ("Wrapping paper", None, "Rack")])
        boxes = list(self.rack.boxes.all())
        self.assertEqual(len(boxes), 3)
        self.assertEqual(len({b.code for b in boxes}), 3)
        # Recorded as arriving here, like a box added on its own.
        self.assertEqual(MoveEvent.objects.filter(to_location=self.rack, moved_by=self.user).count(), 3)
        # And listed as never printed, ready for labels.
        never = [t["code"] for t in self.client.get("/api/label-status").json() if t["state"] == "never"]
        self.assertTrue({b.code for b in boxes} <= set(never))

    def test_same_names_are_allowed(self):
        Box.objects.create(name="Tins", location=self.rack)
        r = self.add(["Tins", "Tins"])
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.rack.boxes.filter(name="Tins").count(), 3)

    def test_fills_free_grid_cells_in_reading_order(self):
        self.rack.grid_columns, self.rack.grid_rows = 2, 3
        self.rack.save()
        Box.objects.create(name="Old", location=self.rack, position=1)  # A1
        Location.objects.create(name="Drawer", parent=self.rack, position=4)  # B2
        r = self.add(["One", "Two", "Three"], fill_slots=True)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual([(b["name"], b["grid_ref"]) for b in r.json()], [("One", "B1"), ("Two", "A2"), ("Three", "A3")])

    def test_refuses_when_the_grid_is_short_of_cells(self):
        self.rack.grid_columns, self.rack.grid_rows = 2, 2
        self.rack.save()
        Box.objects.create(name="Old", location=self.rack, position=3)
        r = self.add(["A", "B", "C", "D"], fill_slots=True)
        self.assertEqual(r.status_code, 400)
        self.assertIn("3 free cells, not enough for 4", r.json()["detail"])
        self.assertEqual(self.rack.boxes.count(), 1)
        # Unplaced, they fit.
        self.assertEqual(self.add(["A", "B", "C", "D"]).status_code, 200)

    def test_fills_the_lowest_free_numbers_without_a_grid(self):
        Box.objects.create(name="Old", location=self.rack, position=1)
        Location.objects.create(name="Shelf", parent=self.rack, position=3)
        Box.objects.create(name="Unplaced", location=self.rack)
        r = self.add(["X", "Y", "Z"], fill_slots=True)
        self.assertEqual([(b["name"], b["position"]) for b in r.json()], [("X", 2), ("Y", 4), ("Z", 5)])

    def test_all_or_none(self):
        with mock.patch("inventory.api.MoveEvent.objects.create", side_effect=[mock.DEFAULT, RuntimeError("boom")]):
            with self.assertRaises(RuntimeError):
                self.add(["One", "Two"])
        self.assertFalse(self.rack.boxes.exists())

    def test_refuses_bad_requests(self):
        for names, status in (
            ([], 400),
            (["", "  "], 400),
            ([f"Box {n}" for n in range(51)], 400),
            (["x" * 101], 400),
            ("Tins", 422),
        ):
            with self.subTest(names=names):
                self.assertEqual(self.add(names).status_code, status)
        self.assertFalse(Box.objects.exists())
        self.assertEqual(post(self.client, "/api/locations/code/NOPE/boxes", {"names": ["A"]}).status_code, 404)
        self.assertEqual(post(Client(), f"/api/locations/code/{self.rack.code}/boxes", {"names": ["A"]}).status_code, 401)

    def test_up_to_the_limit(self):
        r = self.add([f"Box {n}" for n in range(1, 51)] + [""] * 10, fill_slots=True)
        self.assertEqual(r.status_code, 200)
        self.assertEqual([b["position"] for b in r.json()], list(range(1, 51)))


class GridTests(TestCase):
    """A drawer unit laid out as a grid of cells, with removable drawers (boxes) in them."""

    def setUp(self):
        self.client = Client()
        get_user_model().objects.create_user("sam", password="correct horse battery")
        self.client.login(username="sam", password="correct horse battery")
        self.unit = Location.objects.create(name="Tool unit", kind="unit")
        self.front = Location.objects.create(
            name="Front", kind="other", parent=self.unit, position=1, grid_columns=5, grid_rows=5
        )

    def location_body(self, location, **changes):
        body = {
            "name": location.name, "kind": location.kind, "parent_id": location.parent_id,
            "position": location.position, "grid_columns": location.grid_columns,
            "grid_rows": location.grid_rows, "behind_id": location.behind_id,
        }
        return {**body, **changes}

    def test_positions_map_row_by_row_to_lettered_columns(self):
        self.assertEqual(grid_cell(1, 5, 5), (0, 0))
        self.assertEqual(grid_cell(7, 5, 5), (1, 1))
        self.assertEqual(grid_ref(7, 5, 5), "B2")
        self.assertEqual(grid_ref(5, 5, 5), "E1")
        self.assertEqual(grid_ref(25, 5, 5), "E5")
        self.assertEqual(grid_ref(1300, 26, 50), "Z50")
        for not_placed in (None, 0, 26):
            self.assertIsNone(grid_ref(not_placed, 5, 5))
        self.assertEqual(self.front.slot_name(7), "B2")
        self.assertEqual(self.unit.slot_name(7), "7")
        self.assertIsNone(self.unit.grid_ref(7))

    def test_grid_needs_both_sizes_and_stays_in_bounds(self):
        for columns, rows in ((5, None), (None, 5), (0, 5), (27, 5), (5, 51)):
            with self.subTest(columns=columns, rows=rows):
                r = post(self.client, "/api/locations", {"name": "X", "grid_columns": columns, "grid_rows": rows})
                self.assertIn(r.status_code, (400, 422))
                with self.assertRaises(IntegrityError), transaction.atomic():
                    Location.objects.create(name="X", grid_columns=columns, grid_rows=rows)
        with self.assertRaises(ValidationError):
            Location(name="X", grid_columns=5).full_clean()
        r = post(self.client, "/api/locations", {"name": "Wide", "grid_columns": 26, "grid_rows": 50})
        self.assertEqual((r.status_code, r.json()["grid_columns"], r.json()["grid_rows"]), (200, 26, 50))

    def test_api_exposes_grid_refs(self):
        box = Box.objects.create(name="Fuses", location=self.front, position=7)
        Box.objects.create(name="Loose", location=self.front)
        Location.objects.create(name="Fixed", kind="drawer", parent=self.front, position=25)
        detail = self.client.get(f"/api/locations/code/{self.front.code}").json()
        self.assertEqual((detail["grid_columns"], detail["grid_rows"]), (5, 5))
        self.assertEqual(
            [(s["name"], s["grid_ref"]) for s in detail["slots"]], [("Fuses", "B2"), ("Fixed", "E5"), ("Loose", None)]
        )
        self.assertEqual(len(detail["cells"]), 25)
        self.assertEqual([c["grid_ref"] for c in detail["cells"][:7]], ["A1", "B1", "C1", "D1", "E1", "A2", "B2"])
        self.assertEqual(detail["cells"][6]["position"], 7)
        self.assertEqual(self.client.get(f"/api/boxes/{box.code}").json()["grid_ref"], "B2")
        self.assertEqual(self.client.get("/api/search?q=fuses").json()[0]["grid_ref"], "B2")
        found = self.client.get("/api/search?q=fixed").json()[0]
        self.assertEqual((found["position"], found["grid_ref"]), (25, "E5"))
        listed = {l["name"]: l for l in self.client.get("/api/locations").json()}
        self.assertEqual(listed["Fixed"]["grid_ref"], "E5")
        self.assertIsNone(listed["Front"]["grid_ref"])  # the unit itself has no grid
        self.assertEqual(self.client.get(f"/api/locations/code/{self.unit.code}").json()["cells"], [])

    def test_slots_in_a_grid_must_be_cells(self):
        box = Box.objects.create(name="Fuses", location=self.front)
        self.assertEqual(patch(self.client, f"/api/boxes/{box.code}", {"position": 26}).status_code, 400)
        self.assertEqual(patch(self.client, f"/api/boxes/{box.code}", {"position": 25}).status_code, 200)
        r = post(self.client, f"/api/locations/code/{self.front.code}/positions", [{"type": "box", "code": box.code, "position": 30}])
        self.assertEqual(r.status_code, 400)
        r = post(self.client, "/api/boxes", {"name": "x", "location_id": self.front.id, "position": 26})
        self.assertEqual(r.status_code, 400)

    def test_changing_columns_keeps_each_slot_in_its_row_and_column(self):
        b2 = Box.objects.create(name="B2", location=self.front, position=7)
        e5 = Box.objects.create(name="E5", location=self.front, position=25)
        shelf = Location.objects.create(name="C1", parent=self.front, position=3)
        loose = Box.objects.create(name="Loose", location=self.front)
        r = put(self.client, f"/api/locations/{self.front.id}", self.location_body(self.front, grid_columns=6, grid_rows=6))
        self.assertEqual(r.status_code, 200, r.content)
        refs = {s["name"]: (s["position"], s["grid_ref"]) for s in self.client.get(f"/api/locations/code/{self.front.code}").json()["slots"]}
        self.assertEqual(refs, {"B2": (8, "B2"), "E5": (29, "E5"), "C1": (3, "C1"), "Loose": (None, None)})
        for obj in (b2, e5, shelf, loose):
            obj.refresh_from_db()
        self.assertEqual((b2.position, e5.position, shelf.position, loose.position), (8, 29, 3, None))

    def test_resize_that_would_drop_an_occupied_cell_is_refused(self):
        Box.objects.create(name="Fuses", location=self.front, position=25)  # E5
        Box.objects.create(name="Glue", location=self.front, position=7)  # B2
        self.front.refresh_from_db()
        for columns, rows in ((4, 5), (5, 4)):
            with self.subTest(columns=columns, rows=rows):
                r = put(self.client, f"/api/locations/{self.front.id}", self.location_body(self.front, grid_columns=columns, grid_rows=rows))
                self.assertEqual(r.status_code, 400)
                self.assertIn("Fuses (E5)", r.json()["detail"])
                self.assertNotIn("Glue", r.json()["detail"])
        self.front.refresh_from_db()
        self.assertEqual((self.front.grid_columns, self.front.grid_rows), (5, 5))
        self.assertEqual(Box.objects.get(name="Fuses").position, 25)

    def test_removing_and_enabling_a_grid_leaves_positions(self):
        box = Box.objects.create(name="Fuses", location=self.front, position=7)
        r = put(self.client, f"/api/locations/{self.front.id}", self.location_body(self.front, grid_columns=None, grid_rows=None))
        self.assertEqual(r.status_code, 200, r.content)
        box.refresh_from_db()
        self.assertEqual(box.position, 7)
        self.front.refresh_from_db()
        # A plain list 1..N is simply laid out row by row.
        r = put(self.client, f"/api/locations/{self.front.id}", self.location_body(self.front, grid_columns=3, grid_rows=3))
        self.assertEqual(r.status_code, 200, r.content)
        box.refresh_from_db()
        self.assertEqual((box.position, self.client.get(f"/api/boxes/{box.code}").json()["grid_ref"]), (7, "A3"))
        self.front.refresh_from_db()
        r = put(self.client, f"/api/locations/{self.front.id}", self.location_body(self.front, grid_columns=2, grid_rows=2))
        self.assertEqual(r.status_code, 400)

    def test_shared_cells_are_allowed(self):
        Box.objects.create(name="One", location=self.front, position=7)
        Box.objects.create(name="Two", location=self.front, position=7)
        slots = self.client.get(f"/api/locations/code/{self.front.code}").json()["slots"]
        self.assertEqual([s["grid_ref"] for s in slots], ["B2", "B2"])

    def test_admin_resize_remaps_and_refuses(self):
        get_user_model().objects.create_superuser("admin", password="correct horse battery")
        admin = Client()
        admin.login(username="admin", password="correct horse battery")
        box = Box.objects.create(name="Fuses", location=self.front, position=7)
        url = f"/admin/inventory/location/{self.front.id}/change/"
        form = {
            "name": "Front", "kind": "other", "parent": self.unit.id, "position": 1, "grid_columns": 6, "grid_rows": 5,
            "behind": "", "items-TOTAL_FORMS": 0, "items-INITIAL_FORMS": 0, "photos-TOTAL_FORMS": 0, "photos-INITIAL_FORMS": 0,
        }
        self.assertEqual(admin.post(url, form).status_code, 302)
        box.refresh_from_db()
        self.assertEqual(box.position, 8)
        r = admin.post(url, {**form, "grid_columns": 1})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Fuses (B2)")
        r = admin.post(url, {**form, "grid_rows": ""})
        self.assertContains(r, "both columns and rows")


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class ScanningTests(TestCase):
    """What organising by scanning labels needs: looking a code up, and moving a box with its slot at once."""

    def setUp(self):
        self.client = Client()
        get_user_model().objects.create_user("sam", password="correct horse battery")
        self.client.login(username="sam", password="correct horse battery")
        self.shed = Location.objects.create(name="Shed")
        self.drawers = Location.objects.create(
            name="Drawers", kind="unit", parent=self.shed, grid_columns=3, grid_rows=2
        )
        self.box = Box.objects.create(name="Fuses", location=self.shed, position=2)

    def test_look_up_code_says_box_or_location(self):
        r = self.client.get(f"/api/codes/{self.box.code.lower()}")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json(), {"type": "box", "code": self.box.code, "name": "Fuses"})
        r = self.client.get(f"/api/codes/{self.drawers.code}")
        self.assertEqual(r.json(), {"type": "location", "code": self.drawers.code, "name": "Drawers"})
        r = self.client.get("/api/codes/ZZZZZ")
        self.assertEqual(r.status_code, 404)
        self.assertIn("ZZZZZ", r.json()["detail"])
        self.assertEqual(Client().get(f"/api/codes/{self.box.code}").status_code, 401)

    def test_move_with_position_sets_cell_in_one_request(self):
        r = post(self.client, f"/api/boxes/{self.box.code}/move", {"location_id": self.drawers.id, "position": 5})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()["position"], r.json()["grid_ref"]), (5, "B2"))
        self.assertEqual(MoveEvent.objects.filter(box=self.box).count(), 1)

    def test_move_back_restores_old_slot_and_records_both_moves(self):
        post(self.client, f"/api/boxes/{self.box.code}/move", {"location_id": self.drawers.id})
        r = post(self.client, f"/api/boxes/{self.box.code}/move", {"location_id": self.shed.id, "position": 2})
        self.assertEqual((r.json()["location_id"], r.json()["position"]), (self.shed.id, 2))
        paths = [(m["from_path"], m["to_path"]) for m in r.json()["moves"]]
        self.assertCountEqual(paths, [("Shed", "Shed › Drawers"), ("Shed › Drawers", "Shed")])

    def test_move_to_same_place_with_position_changes_only_the_slot(self):
        r = post(self.client, f"/api/boxes/{self.box.code}/move", {"location_id": self.shed.id, "position": 7})
        self.assertEqual(r.json()["position"], 7)
        r = post(self.client, f"/api/boxes/{self.box.code}/move", {"location_id": self.shed.id, "position": None})
        self.assertIsNone(r.json()["position"])
        self.assertFalse(MoveEvent.objects.filter(box=self.box).exists())

    def test_move_with_bad_position_changes_nothing(self):
        r = post(self.client, f"/api/boxes/{self.box.code}/move", {"location_id": self.drawers.id, "position": 7})
        self.assertEqual(r.status_code, 400)
        r = post(self.client, f"/api/boxes/{self.box.code}/move", {"location_id": None, "position": 1})
        self.assertEqual(r.status_code, 400)
        self.box.refresh_from_db()
        self.assertEqual((self.box.location_id, self.box.position), (self.shed.id, 2))
        self.assertFalse(MoveEvent.objects.filter(box=self.box).exists())


class BehindTests(TestCase):
    """A unit two drawers deep: each front drawer's label names the one behind it."""

    def setUp(self):
        self.client = Client()
        get_user_model().objects.create_user("sam", password="correct horse battery")
        self.client.login(username="sam", password="correct horse battery")
        self.unit = Location.objects.create(name="Tool unit", kind="unit")
        self.back = Location.objects.create(name="Back", kind="other", parent=self.unit, position=2, grid_columns=5, grid_rows=5)
        self.front = Location.objects.create(
            name="Front", kind="other", parent=self.unit, position=1, grid_columns=5, grid_rows=5, behind=self.back
        )

    def body(self, location, **changes):
        return {
            "name": location.name, "kind": location.kind, "parent_id": location.parent_id, "position": location.position,
            "grid_columns": location.grid_columns, "grid_rows": location.grid_rows, "behind_id": location.behind_id,
            **changes,
        }

    def test_behind_must_be_another_sibling_without_a_cycle(self):
        url = f"/api/locations/{self.back.id}"
        r = put(self.client, url, self.body(self.back, behind_id=self.back.id))
        self.assertEqual(r.status_code, 400)
        r = put(self.client, url, self.body(self.back, behind_id=self.front.id))
        self.assertEqual(r.status_code, 400)
        self.assertIn("already in front", r.json()["detail"])
        elsewhere = Location.objects.create(name="Shed")
        r = put(self.client, f"/api/locations/{self.front.id}", self.body(self.front, behind_id=elsewhere.id))
        self.assertEqual(r.status_code, 400)
        r = post(self.client, "/api/locations", {"name": "Middle", "parent_id": self.unit.id, "behind_id": self.back.id})
        self.assertEqual((r.status_code, r.json()["behind_id"]), (200, self.back.id))
        r = put(self.client, url, self.body(self.back, behind_id=None))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.client.get(f"/api/locations/code/{self.front.code}").json()["behind_name"], "Back")

    def test_things_behind_match_by_row_and_column(self):
        front = Box.objects.create(name="Screws", location=self.front, position=7)  # B2
        Box.objects.create(name="Wall plugs", location=self.back, position=7)
        Box.objects.create(name="Anchors", location=self.back, position=7)
        Box.objects.create(name="Elsewhere", location=self.back, position=8)
        self.assertEqual([t.name for t in things_behind(self.front, 7)], ["Anchors", "Wall plugs"])
        self.assertEqual(things_behind(self.front, None), [])
        self.assertEqual(things_behind(self.back, 7), [])
        # A back grid one column wider still lines up cell by cell: B2 is now position 8.
        self.back.grid_columns = 6
        self.back.save()
        self.assertEqual([t.name for t in things_behind(self.front, 7)], ["Elsewhere"])
        detail = self.client.get(f"/api/boxes/{front.code}").json()
        self.assertEqual([b["name"] for b in detail["behind"]], ["Elsewhere"])
        elsewhere = Box.objects.get(name="Elsewhere")
        self.assertEqual([b["name"] for b in self.client.get(f"/api/boxes/{elsewhere.code}").json()["in_front"]], ["Screws"])
        cells = self.client.get(f"/api/locations/code/{self.front.code}").json()["cells"]
        self.assertEqual(cells[6]["behind"], ["Elsewhere"])

    def test_things_behind_without_grids_match_the_number(self):
        plain = Location.objects.create(name="Desk", kind="unit")
        back = Location.objects.create(name="Back row", parent=plain)
        front = Location.objects.create(name="Front row", parent=plain, behind=back)
        Box.objects.create(name="Pens", location=back, position=3)
        self.assertEqual([t.name for t in things_behind(front, 3)], ["Pens"])
        self.assertEqual(things_behind(front, 2), [])

    def test_label_names_what_is_behind(self):
        front = Box.objects.create(name="Screws", location=self.front, position=7)
        lonely = Box.objects.create(name="Fuses", location=self.front, position=25)
        back = Box.objects.create(name="Wall plugs", location=self.back, position=7)
        Box.objects.create(name="Anchors", location=self.back, position=7)
        self.assertEqual(box_label(front).behind, "Anchors, Wall plugs")
        self.assertEqual(box_label(lonely).behind, "")
        self.assertEqual(box_label(back).behind, "")
        for slug, *_ in TEMPLATES:
            with self.subTest(template=slug):
                template = builtin(slug)
                self.assertIn("Anchors, Wall plugs", render_label_html(template, [box_label(front)]))
                self.assertNotIn('class="behind"', render_label_html(template, [box_label(lonely)]))
                self.assertNotIn('class="behind"', render_label_html(template, [box_label(back)]))

    def test_deleting_the_location_behind_clears_the_link(self):
        self.assertEqual(self.client.delete(f"/api/locations/{self.back.id}").status_code, 204)
        self.front.refresh_from_db()
        self.assertIsNone(self.front.behind)


class GridLabelTests(TestCase):
    def test_labels_print_the_cell_in_a_grid_and_the_number_otherwise(self):
        unit = Location.objects.create(name="Tool unit", kind="unit")
        back = Location.objects.create(name="Back", kind="other", parent=unit, grid_columns=5, grid_rows=5)
        gridded = box_label(Box.objects.create(name="Screws", location=back, position=13))
        self.assertEqual((gridded.position, gridded.position_text), ("C3", "Slot C3 in Tool unit › Back"))
        plain = box_label(Box.objects.create(name="Fuses", location=unit, position=13))
        self.assertEqual((plain.position, plain.position_text), ("13", "Slot 13 in Tool unit"))
        unplaced = box_label(Box.objects.create(name="Loose", location=back))
        self.assertEqual((unplaced.position, unplaced.position_text), (None, ""))
        drawer = Location.objects.create(name="Drawer", parent=back, position=25)
        self.assertEqual(location_label(drawer).position_text, "Slot E5 in Tool unit › Back")
        for slug, *_ in TEMPLATES:
            with self.subTest(template=slug):
                template = builtin(slug)
                self.assertIn('class="n">C3<', render_label_html(template, [gridded]).replace(' long"', '"'))
                self.assertIn('class="n">13<', render_label_html(template, [plain]).replace("n long", "n"))
                self.assertNotRegex(render_label_html(template, [unplaced]), r'class="n( long)?"')


class DefaultLabelTemplateTests(TestCase):
    """A location's default label template, for the boxes (and child locations) inside it."""

    def setUp(self):
        self.client = Client()
        get_user_model().objects.create_user("sam", password="correct horse battery")
        self.client.login(username="sam", password="correct horse battery")
        call_command("seed_label_templates", stdout=StringIO())
        self.wide = LabelTemplate.objects.get(slug="150x100-2up")
        self.squares = LabelTemplate.objects.get(slug="100x150-6up")
        self.garage = Location.objects.create(name="Garage")
        self.bench = Location.objects.create(name="Workbench", kind="unit", parent=self.garage)
        self.front = Location.objects.create(name="Front", kind="other", parent=self.bench, position=1)
        self.rear = Location.objects.create(name="Rear", kind="other", parent=self.bench, position=2)
        self.box = Box.objects.create(name="Fuses", location=self.front)

    def body(self, location, **changes):
        return {
            "name": location.name, "kind": location.kind, "parent_id": location.parent_id,
            "position": location.position, "default_label_template": None, **changes,
        }

    def test_the_nearest_default_up_the_chain_applies(self):
        self.assertIsNone(self.box.label_default())
        self.bench.default_label_template = self.wide
        self.bench.save()
        self.assertEqual(self.box.label_default(), (self.wide, self.bench))
        self.assertEqual(Box.objects.create(name="Spare", location=self.rear).label_default(), (self.wide, self.bench))
        # A nearer default wins, for that drawer only.
        self.front.default_label_template = self.squares
        self.front.save()
        self.assertEqual(self.box.label_default(), (self.squares, self.front))
        self.assertEqual(self.rear.label_default(), (self.wide, self.bench))
        # A location's own label follows its parent's chain, not its own default.
        self.assertEqual(self.front.own_label_default(), (self.wide, self.bench))
        self.assertIsNone(self.bench.own_label_default())
        self.assertIsNone(Box.objects.create(name="Nowhere").label_default())

    def test_deleting_the_template_clears_the_default(self):
        template = LabelTemplate.objects.create(
            slug="tmp", name="tmp", page_width_mm=100, page_height_mm=150, label_width_mm=100, label_height_mm=150,
            html="x",
        )
        self.bench.default_label_template = template
        self.bench.save()
        template.delete()
        self.bench.refresh_from_db()
        self.assertIsNone(self.bench.default_label_template)
        self.assertIsNone(self.box.label_default())

    def test_api_sets_and_reports_defaults(self):
        r = put(self.client, f"/api/locations/{self.bench.id}", self.body(self.bench, default_label_template="150x100-2up"))
        self.assertEqual((r.status_code, r.json()["default_label_template"]), (200, "150x100-2up"))
        inherited = {
            "template": "150x100-2up", "template_name": self.wide.name,
            "location_code": self.bench.code, "location_name": "Workbench",
        }
        self.assertEqual(self.client.get(f"/api/boxes/{self.box.code}").json()["label_default"], inherited)
        front = self.client.get(f"/api/locations/code/{self.front.code}").json()
        self.assertIsNone(front["default_label_template"])
        self.assertEqual(front["label_default"], inherited)
        self.assertEqual(front["contents_label_default"], inherited)
        bench = self.client.get(f"/api/locations/code/{self.bench.code}").json()
        self.assertIsNone(bench["label_default"])
        self.assertEqual(bench["contents_label_default"], inherited)
        listed = {l["name"]: l["default_label_template"] for l in self.client.get("/api/locations").json()}
        self.assertEqual(listed, {"Garage": None, "Workbench": "150x100-2up", "Front": None, "Rear": None})

        r = put(self.client, f"/api/locations/{self.front.id}", self.body(self.front, default_label_template="100x150-6up"))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.client.get(f"/api/boxes/{self.box.code}").json()["label_default"]["template"], "100x150-6up")

        r = put(self.client, f"/api/locations/{self.bench.id}", self.body(self.bench, default_label_template="nope"))
        self.assertEqual(r.status_code, 400)
        self.bench.refresh_from_db()
        self.assertEqual(self.bench.default_label_template, self.wide)
        # Left out, or null, clears it: an update replaces every setting.
        r = put(self.client, f"/api/locations/{self.bench.id}", {"name": "Workbench", "kind": "unit", "parent_id": self.garage.id})
        self.assertIsNone(r.json()["default_label_template"])
        r = post(self.client, "/api/locations", {"name": "Shelf", "default_label_template": "100x150-3up"})
        self.assertEqual(r.json()["default_label_template"], "100x150-3up")

    def test_labels_pdf_uses_the_template_asked_for(self):
        self.bench.default_label_template = self.wide
        self.bench.save()
        with mock.patch("inventory.api.render_label_pdf", return_value=b"%PDF") as render:
            r = self.client.get(f"/api/labels.pdf?template=100x150-3up&codes={self.box.code}&locations={self.front.code}")
            self.assertEqual(r.status_code, 200)
            template, labels = render.call_args.args
            self.assertEqual((template.slug, [l.name for l in labels]), ("100x150-3up", ["Fuses", "Front"]))
            r = self.client.get(f"/api/labels.pdf?template=150x100-2up&codes={self.box.code}")
            self.assertEqual(render.call_args.args[0].slug, "150x100-2up")
            # The template is always named: one PDF has one page size, so it cannot follow each label's default.
            self.assertEqual(self.client.get(f"/api/labels.pdf?codes={self.box.code}").status_code, 422)
            self.assertEqual(self.client.get(f"/api/labels.pdf?template=nope&codes={self.box.code}").status_code, 404)

    def test_seeding_adds_new_builtins_without_touching_existing_ones(self):
        LabelTemplate.objects.filter(slug="150x100-2up").delete()
        LabelTemplate.objects.filter(slug="100x150-3up").update(css="edited")
        out = StringIO()
        call_command("seed_label_templates", stdout=out)
        self.assertIn("created 150x100-2up", out.getvalue())
        self.assertEqual(LabelTemplate.objects.get(slug="100x150-3up").css, "edited")
        wide = LabelTemplate.objects.get(slug="150x100-2up")
        self.assertEqual((wide.page_width_mm, wide.page_height_mm, wide.per_page), (150, 100, 2))

    def test_wide_strip_prints_everything(self):
        back = Location.objects.create(name="Rear", kind="other", parent=self.bench, grid_columns=3, grid_rows=12)
        self.front.grid_columns, self.front.grid_rows, self.front.behind = 3, 12, back
        self.front.save()
        Box.objects.create(name="Spare fuses", location=back, position=35)
        box = Box.objects.create(name="Resistors", description="E12 kit", location=self.front, position=35)
        html = render_label_html(builtin("150x100-2up"), [box_label(box)])
        for text in ('class="n long">B12<', "Slot B12 in Workbench › Front", "Spare fuses", "E12 kit", box.code):
            self.assertIn(text, html)


# ---------------------------------------------------------------- search

# Words the fake model treats as meaning the same thing; any other word is its own meaning.
SYNONYMS = [{"scissors", "shears"}, {"plasters", "bandages"}, {"torch", "flashlight"}]


class FakeEmbedder:
    """Deterministic stand-in for the search model: a dimension per meaning, summed over the words."""

    name = "fake"
    loads = 0

    def __init__(self):
        FakeEmbedder.loads += 1

    def embed(self, texts):
        import zlib

        import numpy as np

        vectors = np.zeros((len(texts), 256), dtype=np.float32)
        for row, text in enumerate(texts):
            for word in re.findall(r"[a-z]+", text.lower()):
                group = next((min(g) for g in SYNONYMS if word in g), None)
                # A known word outweighs the rest, as "shears" does in "pinking shears".
                vectors[row, zlib.crc32((group or word).encode()) % 256] += 3 if group else 1
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        return vectors / np.where(norms == 0, 1, norms)


class BrokenEmbedder:
    def __init__(self):
        raise OSError("model files missing")


@override_settings(SEARCH_EMBEDDER="inventory.tests.FakeEmbedder")
class SearchTests(TestCase):
    def setUp(self):
        search._embedders.clear()
        search._vectors.clear()
        self.client = Client()
        get_user_model().objects.create_user("sam", password="correct horse battery")
        self.client.login(username="sam", password="correct horse battery")
        # Fixed codes: codes are searched by prefix too, so a random one could match a short query
        # such as "m4" or "scr" (about once in 150 runs, for a code starting M4) and add a result.
        self.garage = Location.objects.create(name="Garage", code="G2222")
        self.shelf = Location.objects.create(name="Shelf", kind="shelf", parent=self.garage, code="G3333")
        self.loft = Location.objects.create(name="Loft", code="G4444")
        self.tools = Box.objects.create(name="Tools", description="Hand tools", location=self.shelf, code="B2222")
        Item.objects.create(box=self.tools, name="Wood screws")
        Item.objects.create(box=self.tools, name="Screwdriver set")
        self.craft = Box.objects.create(name="Craft supplies", location=self.loft, code="B3333")
        Item.objects.create(box=self.craft, name="Pinking shears")
        Item.objects.create(box=self.craft, name="Glue")

    def found(self, q, **params):
        r = self.client.get("/api/search", {"q": q, **params})
        self.assertEqual(r.status_code, 200, r.content)
        return [(h["name"], h["matched_items"], h["related"]) for h in r.json()]

    def test_words_match_by_stem_and_prefix(self):
        self.assertEqual(self.found("screw"), [("Tools", ["Screwdriver set", "Wood screws"], False)])
        self.assertEqual(self.found("screws")[0][:2], ("Tools", ["Screwdriver set", "Wood screws"]))
        # Half-typed words, including ones the stemmer would cut differently.
        self.assertEqual(self.found("scr")[0][0], "Tools")
        Box.objects.create(name="Christmas decorations")
        self.assertEqual(self.found("decorat")[0][0], "Christmas decorations")
        self.assertEqual(self.found("decoration")[0][0], "Christmas decorations")

    def test_every_word_must_match_the_box_its_contents_or_where_it_is(self):
        self.assertEqual(self.found("glue pinking"), [("Craft supplies", ["Glue", "Pinking shears"], False)])
        self.assertEqual(self.found("garage screwdriver"), [("Tools", ["Screwdriver set"], False)])
        self.assertEqual(self.found("loft screwdriver"), [])
        # The location itself is found by its name; boxes in it are not results of their own.
        self.assertEqual(self.found("garage"), [("Garage", [], False)])

    def test_special_characters_never_break_the_query(self):
        for q in ['"', "'", '"screw', "screw*", "NEAR(a b)", "a AND OR NOT", "(", ")", "^", ":", "-", "+",
                  "col:screw", "screw -wood", "{name}", "%", "_", "\\", "; DROP TABLE inventory_box", "日本"]:
            with self.subTest(q=q):
                r = self.client.get("/api/search", {"q": q})
                self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.found('"screw*')[0][0], "Tools")
        self.assertEqual(self.found("wood-screws")[0][0], "Tools")
        self.assertEqual(Box.objects.count(), 2)

    def test_exact_code_comes_first(self):
        other = Box.objects.create(name="Screws spare")
        self.assertEqual(self.found(self.tools.code.lower())[0][0], "Tools")
        self.assertEqual(self.found(other.code)[0][0], "Screws spare")
        self.assertEqual(self.found(self.loft.code)[0][0], "Loft")

    def test_index_follows_create_update_and_delete(self):
        # Through the ORM, as Django admin does, as well as through the API.
        item = Item.objects.create(location=self.loft, name="Hacksaw")
        self.assertEqual(self.found("hacksaw"), [("Loft", ["Hacksaw"], False)])
        item.name = "Tenon saw"
        item.save()
        self.assertEqual(self.found("hacksaw"), [])
        self.assertEqual(self.found("tenon"), [("Loft", ["Tenon saw"], False)])
        item.delete()
        self.assertEqual(self.found("tenon"), [])

        patch(self.client, f"/api/boxes/{self.craft.code}", {"name": "Art supplies"})
        self.assertEqual(self.found("craft"), [])
        self.assertEqual(self.found("art")[0][0], "Art supplies")
        Box.objects.filter(pk=self.craft.pk).update(description="Paints and brushes")
        self.assertEqual(self.found("brushes")[0][0], "Art supplies")
        self.client.delete(f"/api/boxes/{self.craft.code}")
        self.assertEqual(self.found("art"), [])
        self.assertEqual(self.found("pinking"), [])  # its contents went with it

        self.client.put(f"/api/locations/{self.loft.id}", json.dumps({"name": "Attic"}), content_type="application/json")
        self.assertEqual(self.found("loft"), [])
        self.assertEqual(self.found("attic")[0][0], "Attic")
        self.client.delete(f"/api/locations/{self.loft.id}")
        self.assertEqual(self.found("attic"), [])

    def test_hits_say_where_they_are_and_what_matched(self):
        Item.objects.create(location=self.shelf, name="Spare screws", notes="M4")
        r = self.client.get("/api/search", {"q": "screws"}).json()
        by_name = {h["name"]: h for h in r}
        self.assertEqual(by_name["Tools"]["type"], "box")
        self.assertEqual(by_name["Tools"]["location_path"], "Garage › Shelf")
        self.assertEqual(by_name["Shelf"]["type"], "location")
        self.assertEqual(by_name["Shelf"]["kind"], "shelf")
        self.assertEqual(by_name["Shelf"]["location_path"], "Garage")
        self.assertEqual(by_name["Shelf"]["matched_items"], ["Spare screws"])
        self.assertEqual(self.found("m4"), [("Shelf", ["Spare screws"], False)])  # notes are searched too

    def test_location_filter(self):
        self.assertEqual(self.found("screw", location_id=self.garage.id)[0][0], "Tools")
        self.assertEqual(self.found("screw", location_id=self.loft.id), [])
        self.assertEqual(self.found("shelf", location_id=self.garage.id)[0][0], "Shelf")
        self.assertEqual(self.client.get("/api/search", {"q": "x", "location_id": 9999}).status_code, 404)

    def test_related_results_come_after_keyword_ones(self):
        Item.objects.create(location=self.garage, name="Scissors")
        Box.objects.create(name="First aid", location=self.loft).items.create(name="Bandages")
        self.assertEqual(
            self.found("scissors"),
            [("Garage", ["Scissors"], False), ("Craft supplies", ["Pinking shears"], True)],
        )
        self.assertEqual(self.found("plasters"), [("First aid", ["Bandages"], True)])
        self.assertEqual(self.found("plasters", location_id=self.garage.id), [])
        self.assertEqual(self.found("goldfish"), [])
        self.assertEqual(Embedding.objects.count(), Box.objects.count() + Location.objects.count() + Item.objects.count())

    def test_related_results_follow_edits(self):
        self.assertEqual(self.found("flashlight"), [])
        item = Item.objects.create(box=self.tools, name="Head torch")
        self.assertEqual(self.found("flashlight"), [("Tools", ["Head torch"], True)])
        item.name = "Head lamp"
        item.save()
        self.assertFalse(Embedding.objects.filter(kind="item", object_id=item.pk).exists())  # dropped on save
        self.assertEqual(self.found("flashlight"), [])
        item.delete()
        self.assertFalse(Embedding.objects.filter(kind="item", object_id=item.pk).exists())

    def test_vectors_are_never_cached_from_a_rolled_back_transaction(self):
        # A rollback rolls back the id sequence too, so different vectors come back with the same
        # row count and highest id, which is all the cache checks.
        with transaction.atomic():
            Item.objects.create(box=self.tools, name="Head torch")
            self.assertEqual(self.found("flashlight"), [("Tools", ["Head torch"], True)])
            transaction.set_rollback(True)
        Item.objects.create(box=self.tools, name="Head lamp")
        self.assertEqual(self.found("flashlight"), [])

    def test_related_results_are_capped(self):
        for n in range(search.RELATED_LIMIT + 3):
            Box.objects.create(name=f"Box {n}").items.create(name="Shears")
        self.assertEqual(len(self.found("scissors")), search.RELATED_LIMIT)

    @override_settings(SEARCH_EMBEDDER="inventory.tests.BrokenEmbedder")
    def test_keyword_only_without_the_model(self):
        with self.assertLogs("inventory.search", "WARNING"):
            self.assertEqual(self.found("shears"), [("Craft supplies", ["Pinking shears"], False)])
        self.assertEqual(self.found("scissors"), [])
        self.assertFalse(Embedding.objects.exists())

    @override_settings(SEARCH_EMBEDDER="")
    def test_keyword_only_when_switched_off(self):
        self.assertEqual(self.found("scissors"), [])
        self.assertEqual(self.found("pinking")[0][0], "Craft supplies")

    def test_model_loads_once_and_rebuild_command_is_idempotent(self):
        FakeEmbedder.loads = 0
        self.found("scissors")
        self.found("glue")
        self.assertEqual(FakeEmbedder.loads, 1)
        out = StringIO()
        call_command("rebuild_search_index", stdout=out)
        self.assertIn("embedded 0 new or changed texts", out.getvalue())
        # Losing the index and the vectors (or the triggers, which SQLite drops when a
        # migration rebuilds a table) is put right by running it again.
        Embedding.objects.all().delete()
        search.uninstall()
        call_command("rebuild_search_index", stdout=out)
        call_command("rebuild_search_index", stdout=out)
        self.assertEqual(self.found("screw")[0][0], "Tools")
        Item.objects.create(location=self.loft, name="Hacksaw")
        self.assertEqual(self.found("hacksaw")[0][0], "Loft")
        self.assertEqual(Embedding.objects.count(), Box.objects.count() + Location.objects.count() + Item.objects.count())


@override_settings(SEARCH_EMBEDDER="inventory.tests.FakeEmbedder")
class VectorCacheTests(TransactionTestCase):
    """The vector cache as the server uses it: autocommit, with every change committed at once."""

    def setUp(self):
        search._embedders.clear()
        search._vectors.clear()
        self.tools = Box.objects.create(name="Tools", code="B2222")
        Item.objects.create(box=self.tools, name="Wood screws")

    def related(self, q):
        return [(h.pk, sorted(h.item_ids)) for h in search.search(q) if h.related]

    def test_cache_is_reused_and_follows_an_edit_of_the_newest_vector(self):
        self.assertEqual(self.related("flashlight"), [])
        torch = Item.objects.create(box=self.tools, name="Head torch")
        self.assertEqual(self.related("flashlight"), [(self.tools.pk, [torch.pk])])
        cached = search._vectors["matrix"]
        self.related("flashlight")
        self.assertIs(search._vectors["matrix"], cached)  # nothing changed, nothing reloaded

        # The newest vector is dropped by the trigger and made again: same count, and SQLite
        # would reuse the highest id but for AUTOINCREMENT, which this relies on.
        newest = Embedding.objects.get(kind="item", object_id=torch.pk).pk
        torch.name = "Head lamp"
        torch.save()
        self.assertEqual(self.related("flashlight"), [])
        self.assertGreater(Embedding.objects.get(kind="item", object_id=torch.pk).pk, newest)


MCP_TOKEN = "test-token-for-mcp"
MODERN = "2026-07-28"


@override_settings(MCP_TOKEN=MCP_TOKEN, PUBLIC_URL="https://storage.example.com",
                   SEARCH_EMBEDDER="inventory.tests.FakeEmbedder")
class McpTests(TestCase):
    """The read-only MCP server at /api/mcp (inventory/mcp.py), in both protocol eras."""

    def setUp(self):
        search._embedders.clear()
        search._vectors.clear()
        user = get_user_model().objects.create_user("sam", password="correct horse battery")
        self.garage = Location.objects.create(name="Garage")
        self.unit = Location.objects.create(name="Tool unit", kind="unit", parent=self.garage, position=1)
        self.front = Location.objects.create(name="Front", kind="other", parent=self.unit, grid_columns=2, grid_rows=2)
        self.back = Location.objects.create(name="Back", kind="other", parent=self.unit, grid_columns=2, grid_rows=2)
        self.front.behind = self.back
        self.front.save()
        self.tools = Box.objects.create(name="Tools", description="Hand tools", location=self.front, position=3)
        Item.objects.create(box=self.tools, name="Wood screws", quantity=200, notes="4x40mm")
        Item.objects.create(box=self.tools, name="Screwdriver set")
        self.spares = Box.objects.create(name="Spares", location=self.back, position=3)
        self.craft = Box.objects.create(name="Craft supplies")
        Item.objects.create(box=self.craft, name="Pinking shears")
        Item.objects.create(location=self.garage, name="Lawn mower")
        MoveEvent.objects.create(box=self.tools, to_location=self.front, to_path=self.front.path, moved_by=user)

    # ------------------------------------------------ helpers

    def post(self, body, headers=None, token=MCP_TOKEN, raw=False, **extra):
        headers = {"Accept": "application/json, text/event-stream", **(headers or {})}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        data = body if raw else json.dumps(body)
        return Client().post("/api/mcp", data, content_type="application/json", headers=headers, **extra)

    def legacy(self, method, params=None, version="2025-11-25", rid=1):
        message = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            message["params"] = params
        return self.post(message, {"MCP-Protocol-Version": version} if version else {})

    def modern(self, method, params=None, headers=None, version=MODERN, rid=1):
        params = {**(params or {}), "_meta": {
            "io.modelcontextprotocol/protocolVersion": version,
            "io.modelcontextprotocol/clientCapabilities": {},
        }}
        sent = {"MCP-Protocol-Version": version, "Mcp-Method": method}
        if method == "tools/call":
            sent["Mcp-Name"] = params["name"]
        sent.update(headers or {})
        return self.post({"jsonrpc": "2.0", "id": rid, "method": method, "params": params},
                         {k: v for k, v in sent.items() if v is not None})

    def tool(self, name, **arguments):
        r = self.legacy("tools/call", {"name": name, "arguments": arguments})
        self.assertEqual(r.status_code, 200, r.content)
        result = r.json()["result"]
        return result["content"][0]["text"], result["isError"]

    # ------------------------------------------------ access

    @override_settings(MCP_TOKEN="")
    def test_disabled_without_a_token(self):
        self.assertEqual(self.post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code, 404)
        self.assertEqual(Client().get("/api/mcp").status_code, 404)

    def test_missing_or_wrong_token_is_401(self):
        for token in (None, "wrong", "", MCP_TOKEN + "x"):
            r = self.post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, token=token)
            self.assertEqual(r.status_code, 401, token)
            self.assertIn("Bearer", r["WWW-Authenticate"])
        r = self.post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, token=None,
                      headers={"Authorization": f"Basic {MCP_TOKEN}"})
        self.assertEqual(r.status_code, 401)
        # A browser session is no substitute for the token, and no cookie is ever set.
        c = Client()
        c.login(username="sam", password="correct horse battery")
        self.assertEqual(c.post("/api/mcp", "{}", content_type="application/json").status_code, 401)
        self.assertNotIn("Set-Cookie", self.legacy("tools/list").headers)

    def test_foreign_origin_is_403(self):
        r = self.post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, {"Origin": "https://evil.example"})
        self.assertEqual(r.status_code, 403)
        r = self.post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, {"Origin": "https://storage.example.com"})
        self.assertEqual(r.status_code, 200)
        r = self.post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, {"Origin": "https://web-x.trove.dev.localhost"})
        self.assertEqual(r.status_code, 403)

    @override_settings(EXTRA_ORIGINS=["https://web-x.trove.dev.localhost", "https://192.168.1.5:20001"])
    def test_extra_origins_are_accepted_too(self):
        for origin in ("https://storage.example.com", "https://web-x.trove.dev.localhost", "https://192.168.1.5:20001"):
            r = self.post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, {"Origin": origin})
            self.assertEqual(r.status_code, 200, origin)
        r = self.post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, {"Origin": "https://evil.example"})
        self.assertEqual(r.status_code, 403)

    def test_get_and_delete_are_405_and_trailing_slash_does_not_redirect(self):
        auth = {"Authorization": f"Bearer {MCP_TOKEN}"}
        self.assertEqual(Client().get("/api/mcp", headers=auth).status_code, 405)
        self.assertEqual(Client().delete("/api/mcp", headers=auth).status_code, 405)
        r = Client().post("/api/mcp/", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}),
                          content_type="application/json", headers=auth)
        self.assertEqual((r.status_code, r.json()["result"]), (200, {}))

    # ------------------------------------------------ legacy era (initialize handshake)

    def test_initialize_and_initialized_notification(self):
        r = self.legacy("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                       "clientInfo": {"name": "t", "version": "1"}}, version=None)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "application/json")
        self.assertNotIn("Mcp-Session-Id", r.headers)
        result = r.json()["result"]
        self.assertEqual(result["protocolVersion"], "2025-06-18")
        self.assertEqual(result["capabilities"], {"tools": {"listChanged": False}})
        self.assertIn("Locations are fixed places", result["instructions"])
        # An unknown version is answered with the newest one this server speaks.
        r = self.legacy("initialize", {"protocolVersion": "2099-01-01", "capabilities": {}}, version=None)
        self.assertEqual(r.json()["result"]["protocolVersion"], "2025-11-25")

        r = self.post({"jsonrpc": "2.0", "method": "notifications/initialized"}, {"MCP-Protocol-Version": "2025-06-18"})
        self.assertEqual((r.status_code, r.content), (202, b""))

    def test_tools_list(self):
        r = self.legacy("tools/list")
        tools = {t["name"]: t for t in r.json()["result"]["tools"]}
        self.assertEqual(set(tools), {"list_inventory", "search", "get_box", "get_location"})
        for tool in tools.values():
            self.assertTrue(tool["annotations"]["readOnlyHint"])
            self.assertEqual(tool["inputSchema"]["type"], "object")
        self.assertEqual(tools["get_box"]["inputSchema"]["required"], ["code"])
        self.assertNotIn("resultType", r.json()["result"])

    def test_protocol_version_header(self):
        self.assertEqual(self.legacy("tools/list", version=None).status_code, 200)  # assumed 2025-03-26
        r = self.legacy("tools/list", version="1999-01-01")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["error"]["code"], -32022)
        self.assertIn(MODERN, r.json()["error"]["data"]["supported"])
        # The modern version claimed in the header but missing from the body.
        r = self.legacy("tools/list", version=MODERN)
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (400, -32020))

    def test_unknown_method_and_tool(self):
        r = self.legacy("resources/list")
        self.assertEqual((r.status_code, r.json()["error"]["code"], r.json()["id"]), (200, -32601, 1))
        r = self.legacy("tools/call", {"name": "delete_everything", "arguments": {}})
        self.assertEqual(r.json()["error"]["code"], -32602)

    def test_malformed_messages(self):
        r = self.post("{not json", raw=True)
        self.assertEqual((r.status_code, r.json()["error"]["code"], r.json()["id"]), (400, -32700, None))
        r = self.post([{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}])
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (400, -32600))
        for body in ({"id": 1, "method": "tools/list"}, "x", {"jsonrpc": "2.0", "id": None, "method": "ping"},
                     {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": []}):
            self.assertEqual(self.post(body).status_code, 400, body)
        r = Client().post("/api/mcp", "x", content_type="text/plain", headers={"Authorization": f"Bearer {MCP_TOKEN}"})
        self.assertEqual(r.status_code, 415)
        # A client's response to us (we never ask) is simply accepted.
        self.assertEqual(self.post({"jsonrpc": "2.0", "id": 5, "result": {}}).status_code, 202)

    # ------------------------------------------------ modern era (2026-07-28, stateless)

    def test_modern_discover_list_and_call(self):
        r = self.modern("server/discover")
        self.assertEqual(r.status_code, 200, r.content)
        result = r.json()["result"]
        self.assertEqual(result["resultType"], "complete")
        self.assertIn(MODERN, result["supportedVersions"])
        self.assertEqual(result["capabilities"], {"tools": {}})
        self.assertIn("ttlMs", result)
        self.assertEqual(result["_meta"]["io.modelcontextprotocol/serverInfo"]["name"], "trove")
        result = self.modern("tools/list").json()["result"]
        self.assertEqual((len(result["tools"]), result["cacheScope"]), (4, "private"))
        r = self.modern("tools/call", {"name": "get_box", "arguments": {"code": self.tools.code}})
        self.assertIn("Wood screws x200 (4x40mm)", r.json()["result"]["content"][0]["text"])
        # A non-ASCII tool name would travel base64-wrapped; the wrapping is undone before comparing.
        r = self.modern("tools/call", {"name": "get_box", "arguments": {"code": self.tools.code}},
                        {"Mcp-Name": "=?base64?Z2V0X2JveA==?="})
        self.assertEqual(r.status_code, 200)

    def test_modern_header_checks_and_errors(self):
        for headers in ({"MCP-Protocol-Version": None}, {"MCP-Protocol-Version": "2025-11-25"},
                        {"Mcp-Method": None}, {"Mcp-Method": "tools/call"}):
            r = self.modern("tools/list", headers=headers)
            self.assertEqual((r.status_code, r.json()["error"]["code"]), (400, -32020), headers)
        r = self.modern("tools/call", {"name": "get_box", "arguments": {"code": "X"}}, {"Mcp-Name": "search"})
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (400, -32020))
        r = self.modern("tools/list", version="2099-01-01")
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (400, -32022))
        self.assertEqual(r.json()["error"]["data"]["requested"], "2099-01-01")
        r = self.modern("ping")  # removed in 2026-07-28
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (404, -32601))
        r = self.modern("tools/call", {"name": "nope", "arguments": {}})
        self.assertEqual(r.json()["error"]["code"], -32602)

    # ------------------------------------------------ tools

    def test_list_inventory(self):
        text, error = self.tool("list_inventory")
        self.assertFalse(error)
        lines = text.splitlines()
        self.assertIn("Inventory: 4 locations, 3 boxes, 4 items.", lines[0])
        self.assertIn(f"[{self.garage.code}] Garage (room): Lawn mower", lines)
        self.assertIn(f"  [{self.unit.code}] Tool unit (slot 1; unit)", lines)
        self.assertIn(f"    [{self.front.code}] Front (other; grid 2 wide x 2 high; in front of Back)", lines)
        self.assertIn(f'      [{self.tools.code}] BOX Tools (cell A2; "Hand tools"; behind it: Spares): '
                      "Screwdriver set; Wood screws x200 (4x40mm)", lines)
        self.assertIn(f"      [{self.spares.code}] BOX Spares (cell A2): empty", lines)
        self.assertEqual(lines[-2:], ["Boxes with no location:", f"  [{self.craft.code}] BOX Craft supplies: Pinking shears"])

    def test_search(self):
        text, error = self.tool("search", query="screws")
        self.assertFalse(error)
        self.assertIn(f"[{self.tools.code}] BOX Tools - in Garage › Tool unit › Front, cell A2", text)
        self.assertIn("matching contents: Screwdriver set; Wood screws", text)
        text, _ = self.tool("search", query="scissors")
        self.assertIn("Craft supplies - in no location", text)
        self.assertIn("related by meaning", text)
        text, _ = self.tool("search", query="screws", within=self.back.code)
        self.assertIn("No matches", text)
        self.assertIn("list_inventory", text)
        text, error = self.tool("search", query="screws", within="ZZZZZ")
        self.assertTrue(error)
        text, error = self.tool("search")
        self.assertTrue(error)

    def test_get_box(self):
        text, error = self.tool("get_box", code=self.tools.code.lower())
        self.assertFalse(error)
        self.assertIn(f"Link: https://storage.example.com/box/{self.tools.code}", text)
        self.assertIn(f"Location: Garage › Tool unit › Front [{self.front.code}], cell A2", text)
        self.assertIn(f"Behind it: Spares [{self.spares.code}]", text)
        self.assertIn("- Wood screws x200 (4x40mm)", text)
        self.assertIn("-> Garage › Tool unit › Front by sam", text)
        text, _ = self.tool("get_box", code=self.spares.code)
        self.assertIn(f"In front of it: Tools [{self.tools.code}]", text)

    def test_get_location(self):
        text, error = self.tool("get_location", code=self.front.code)
        self.assertFalse(error)
        self.assertIn(f"Link: https://storage.example.com/location/{self.front.code}", text)
        self.assertIn("Path: Garage › Tool unit › Front", text)
        self.assertIn(f"Behind it: Back [{self.back.code}]", text)
        self.assertIn(f"- [{self.tools.code}] BOX Tools (cell A2): Screwdriver set; Wood screws", text)
        text, _ = self.tool("get_location", code=self.garage.code)
        self.assertIn("- Lawn mower", text)
        self.assertIn("[2 box(es) inside]", text)

    def test_unknown_codes_are_tool_errors(self):
        text, error = self.tool("get_box", code="ZZZZZ")
        self.assertTrue(error)
        self.assertIn("No box has the code 'ZZZZZ'", text)
        text, error = self.tool("get_box", code=self.garage.code)
        self.assertTrue(error)
        self.assertIn("use get_location", text)
        text, error = self.tool("get_location", code=self.tools.code)
        self.assertIn("use get_box", text)
        self.assertTrue(self.tool("get_location")[1])

    def test_read_only(self):
        counts = (Location.objects.count(), Box.objects.count(), Item.objects.count(), MoveEvent.objects.count())
        for name, args in (("list_inventory", {}), ("search", {"query": "screws"}),
                           ("get_box", {"code": self.tools.code}), ("get_location", {"code": self.unit.code})):
            self.tool(name, **args)
        self.assertEqual(counts, (Location.objects.count(), Box.objects.count(), Item.objects.count(),
                                  MoveEvent.objects.count()))


# ---------------------------------------------------------------- printed labels going out of date


@override_settings(MCP_TOKEN="", PUBLIC_URL="https://storage.example.com")
class AccessTokenTests(TestCase):
    """Personal access tokens for the MCP server: made and revoked in the app, stored hashed."""

    PASSWORD = "correct horse battery"

    def setUp(self):
        User = get_user_model()
        self.sam = User.objects.create_user("sam", password=self.PASSWORD)
        self.kim = User.objects.create_user("kim", password=self.PASSWORD)
        self.admin = User.objects.create_superuser("admin", password=self.PASSWORD, is_staff=True)
        Box.objects.create(name="Tools")

    def client_for(self, user):
        c = Client()
        c.login(username=user.username, password=self.PASSWORD)
        return c

    def create(self, user, name="Claude on my laptop"):
        r = post(self.client_for(user), "/api/access-tokens", {"name": name})
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def mcp(self, token, method="tools/list", params=None):
        headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        body = {"jsonrpc": "2.0", "id": 1, "method": method, **({"params": params} if params else {})}
        return Client().post("/api/mcp", json.dumps(body), content_type="application/json", headers=headers)

    def test_create_returns_the_token_once_and_stores_only_a_hash(self):
        made = self.create(self.sam)
        token = made["token"]
        self.assertTrue(token.startswith("trove_"))
        self.assertGreaterEqual(len(token), 40)
        self.assertEqual(made["prefix"], token[:10])
        self.assertEqual((made["name"], made["owner"], made["mine"], made["last_used_at"]),
                         ("Claude on my laptop", "sam", True, None))
        record = AccessToken.objects.get()
        self.assertEqual(record.token_hash, hashlib.sha256(token.encode()).hexdigest())
        for field in AccessToken._meta.concrete_fields:
            self.assertNotEqual(str(field.value_from_object(record)), token, field.name)
        listed = self.client_for(self.sam).get("/api/access-tokens").json()
        self.assertEqual(listed["mcp_url"], "https://storage.example.com/api/mcp")
        self.assertFalse(listed["can_manage_all"])
        self.assertEqual([t["id"] for t in listed["tokens"]], [made["id"]])
        self.assertNotIn(token, json.dumps(listed))
        self.assertNotIn("token", listed["tokens"][0])
        # Two tokens are never the same.
        self.assertNotEqual(self.create(self.sam)["token"], token)

    def test_name_is_required_and_login_too(self):
        r = post(self.client_for(self.sam), "/api/access-tokens", {"name": "  "})
        self.assertEqual(r.status_code, 400)
        r = post(self.client_for(self.sam), "/api/access-tokens", {"name": "x" * 101})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(post(Client(), "/api/access-tokens", {"name": "x"}).status_code, 401)
        self.assertEqual(Client().get("/api/access-tokens").status_code, 401)
        self.assertFalse(AccessToken.objects.exists())

    def test_a_personal_token_works_for_mcp_and_the_request_is_its_owners(self):
        token = self.create(self.sam)["token"]
        r = self.mcp(token)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual({t["name"] for t in r.json()["result"]["tools"]},
                         {"list_inventory", "search", "get_box", "get_location"})
        r = self.mcp(token, "tools/call", {"name": "list_inventory", "arguments": {}})
        self.assertIn("BOX Tools", r.json()["result"]["content"][0]["text"])
        from . import mcp
        request = mock.Mock(headers={"Authorization": f"Bearer {token}"})
        self.assertTrue(mcp._authorised(request))
        self.assertEqual(request.user, self.sam)

    def test_endpoint_exists_while_a_usable_token_exists(self):
        self.assertEqual(self.mcp("anything").status_code, 404)
        made = self.create(self.sam)
        self.assertEqual(self.mcp(None).status_code, 401)
        post(self.client_for(self.sam), "/api/access-tokens", {"name": "Second"})
        for t in self.client_for(self.sam).get("/api/access-tokens").json()["tokens"]:
            self.client_for(self.sam).delete(f"/api/access-tokens/{t['id']}")
        self.assertEqual(self.mcp(made["token"]).status_code, 404)

    def test_revoked_unknown_and_deactivated_tokens_fail(self):
        sam = self.create(self.sam)
        kim = self.create(self.kim)
        self.assertEqual(self.mcp(sam["token"]).status_code, 200)
        for bad in ("trove_" + "x" * 43, sam["token"] + "x", sam["token"][:-1], sam["prefix"], "not-a-trove-token"):
            r = self.mcp(bad)
            self.assertEqual(r.status_code, 401, bad)
            self.assertIn("Bearer", r["WWW-Authenticate"])
        # Revoked: fails at once.
        self.assertEqual(self.client_for(self.sam).delete(f"/api/access-tokens/{sam['id']}").status_code, 204)
        self.assertEqual(self.mcp(sam["token"]).status_code, 401)
        self.assertIsNotNone(AccessToken.objects.get(pk=sam["id"]).revoked_at)
        self.assertEqual(self.client_for(self.sam).get("/api/access-tokens").json()["tokens"], [])
        # A deactivated account's tokens stop working.
        self.assertEqual(self.mcp(kim["token"]).status_code, 200)
        self.kim.is_active = False
        self.kim.save()
        self.assertIn(self.mcp(kim["token"]).status_code, (401, 404))
        self.create(self.admin)  # so the endpoint exists
        self.assertEqual(self.mcp(kim["token"]).status_code, 401)

    @override_settings(MCP_TOKEN="legacy-shared-token")
    def test_legacy_mcp_token_still_works_alongside_personal_ones(self):
        self.assertEqual(self.mcp("legacy-shared-token").status_code, 200)
        token = self.create(self.sam)["token"]
        self.assertEqual(self.mcp(token).status_code, 200)
        self.assertEqual(self.mcp("legacy-shared-tokenx").status_code, 401)
        from . import mcp
        request = mock.Mock(headers={"Authorization": "Bearer legacy-shared-token"}, user="untouched")
        self.assertTrue(mcp._authorised(request))
        self.assertEqual(request.user, "untouched")

    def test_users_cannot_see_or_revoke_each_others_tokens(self):
        sam = self.create(self.sam)
        kim = self.create(self.kim)
        listed = self.client_for(self.sam).get("/api/access-tokens").json()["tokens"]
        self.assertEqual([t["id"] for t in listed], [sam["id"]])
        self.assertEqual(self.client_for(self.sam).delete(f"/api/access-tokens/{kim['id']}").status_code, 404)
        self.assertIsNone(AccessToken.objects.get(pk=kim["id"]).revoked_at)
        self.assertEqual(self.mcp(kim["token"]).status_code, 200)

    def test_an_admin_sees_and_revokes_everyones(self):
        sam = self.create(self.sam)
        own = self.create(self.admin, "Admin's")
        listed = self.client_for(self.admin).get("/api/access-tokens").json()
        self.assertTrue(listed["can_manage_all"])
        self.assertEqual({(t["owner"], t["mine"]) for t in listed["tokens"]}, {("sam", False), ("admin", True)})
        self.assertEqual(self.client_for(self.admin).delete(f"/api/access-tokens/{sam['id']}").status_code, 204)
        self.assertEqual(self.mcp(sam["token"]).status_code, 401)
        self.assertEqual(self.mcp(own["token"]).status_code, 200)
        # Staff without the permission are ordinary users here.
        self.kim.is_staff = True
        self.kim.save()
        self.assertFalse(self.client_for(self.kim).get("/api/access-tokens").json()["can_manage_all"])

    def test_last_used_is_updated_but_not_on_every_request(self):
        made = self.create(self.sam)
        record = AccessToken.objects.get(pk=made["id"])
        self.assertIsNone(record.last_used_at)
        self.mcp(made["token"])
        record.refresh_from_db()
        first = record.last_used_at
        self.assertIsNotNone(first)
        self.mcp(made["token"])
        record.refresh_from_db()
        self.assertEqual(record.last_used_at, first)
        later = first + timedelta(minutes=6)
        with mock.patch("django.utils.timezone.now", return_value=later):
            self.mcp(made["token"])
        record.refresh_from_db()
        self.assertEqual(record.last_used_at, later)
        listed = self.client_for(self.sam).get("/api/access-tokens").json()["tokens"][0]
        self.assertIsNotNone(listed["last_used_at"])

    def test_tokens_are_not_logged(self):
        token = self.create(self.sam)["token"]
        with self.assertNoLogs("inventory", "DEBUG"), self.assertNoLogs("django", "WARNING"):
            self.mcp(token)
        with self.assertLogs("django", "WARNING") as logs:
            self.mcp(token + "x")
        self.assertNotIn(token, "\n".join(logs.output))


class LabelStatusTests(TestCase):
    """Labels remember what they said when printed, and say when they would print differently now."""

    def setUp(self):
        self.client = Client()
        self.user = get_user_model().objects.create_user("sam", password="correct horse battery")
        self.client.login(username="sam", password="correct horse battery")
        call_command("seed_label_templates", stdout=StringIO())
        self.full = LabelTemplate.objects.get(slug="100x150-full")
        self.squares = LabelTemplate.objects.get(slug="100x150-6up")  # no description on it
        self.garage = Location.objects.create(name="Garage")
        self.unit = Location.objects.create(name="Tool unit", kind="unit", parent=self.garage, grid_columns=3, grid_rows=3)
        self.box = Box.objects.create(name="Fuses", description="Glass, 5x20", location=self.unit, position=4)
        self.render = mock.patch("inventory.api.render_label_pdf", side_effect=self.fake_pdf)
        self.render.start()
        self.addCleanup(self.render.stop)

    @staticmethod
    def fake_pdf(template, labels, used=None):
        render_label_html(template, labels, used)  # WeasyPrint needs Pango; the HTML is what matters here
        return b"%PDF"

    def print_labels(self, template="100x150-full", boxes=(), locations=()):
        query = "&".join([f"template={template}", *(f"codes={c}" for c in boxes), *(f"locations={c}" for c in locations)])
        r = self.client.get(f"/api/labels.pdf?{query}")
        self.assertEqual(r.status_code, 200, r.content)

    def box_status(self, box=None):
        return self.client.get(f"/api/boxes/{(box or self.box).code}").json()["label_status"]

    def location_status(self, location):
        return self.client.get(f"/api/locations/code/{location.code}").json()["label_status"]

    def changes(self, status):
        return [(c["label"], c["was"], c["now"]) for c in status["changes"]]

    def test_used_fields_are_those_the_template_reads(self):
        template = LabelTemplate(
            slug="t", name="t", page_width_mm=100, page_height_mm=150, label_width_mm=100, label_height_mm=150,
            html="{% if position %}<b>{{ position_text }}</b>{% endif %}{% if behind and True %}x{% endif %}"
                 "{% for c in name %}{{ forloop.counter }}{% endfor %}<img src='{{ qr }}'>",
        )
        used = []
        render_label_html(template, [box_label(self.box), box_label(Box.objects.create(name="Loose"))], used)
        # Inside {% if %} counts; Django's own names and the QR image do not (the QR stands for the url).
        self.assertEqual(used[0], {
            "name": "Fuses", "url": self.box.url, "position": "A2", "position_text": "Slot A2 in Tool unit", "behind": "",
        })
        # A branch not taken reads nothing.
        self.assertEqual(set(used[1]), {"name", "url", "position", "behind"})
        self.assertIsNone(used[1]["position"])

    def test_printing_records_and_the_states_follow(self):
        self.assertEqual(self.box_status()["state"], "never")
        self.print_labels(boxes=[self.box.code])
        printed = self.box.label_print
        self.assertEqual((printed.template, printed.printed_by, printed.template_slug), (self.full, self.user, "100x150-full"))
        self.assertEqual(printed.fields["name"], "Fuses")
        self.assertNotIn("qr", printed.fields)
        self.assertNotIn("location", printed.fields)  # the full label does not print it
        status = self.box_status()
        self.assertEqual((status["state"], status["template"], status["changes"]), ("current", "100x150-full", []))

        patch(self.client, f"/api/boxes/{self.box.code}", {"name": "Spare fuses"})
        status = self.box_status()
        self.assertEqual(status["state"], "outdated")
        self.assertEqual(self.changes(status), [("Name", "Fuses", "Spare fuses")])
        self.assertFalse(status["template_changed"])

        # Reprinting clears it, and only the latest print is kept.
        self.print_labels(boxes=[self.box.code])
        self.assertEqual(self.box_status()["state"], "current")
        self.assertEqual(LabelPrint.objects.count(), 1)

    def test_a_field_the_template_does_not_show_does_not_flag(self):
        self.print_labels("100x150-6up", boxes=[self.box.code])
        patch(self.client, f"/api/boxes/{self.box.code}", {"description": "Ceramic"})
        self.assertEqual(self.box_status()["state"], "current")
        # With a template that shows it, it does.
        self.print_labels("100x150-full", boxes=[self.box.code])
        patch(self.client, f"/api/boxes/{self.box.code}", {"description": "Glass"})
        self.assertEqual(self.changes(self.box_status()), [("Description", "Ceramic", "Glass")])

    def test_moving_and_changing_cell(self):
        self.print_labels("100x150-6up", boxes=[self.box.code])
        patch(self.client, f"/api/boxes/{self.box.code}", {"position": 9})
        self.assertEqual(self.changes(self.box_status()), [("Position", "A2", "C3")])  # "Slot" is not repeated

        self.print_labels("100x150-6up", boxes=[self.box.code])
        shelf = Location.objects.create(name="Shelf", kind="shelf", parent=self.garage)
        post(self.client, f"/api/boxes/{self.box.code}/move", {"location_id": shelf.id})
        self.assertEqual(self.changes(self.box_status()), [("Position", "C3", None), ("Position in", "Tool unit", "")])
        # A template that prints where it is says so.
        LabelTemplate.objects.create(
            slug="where", name="Where", page_width_mm=100, page_height_mm=150, label_width_mm=100, label_height_mm=150,
            html="{{ name }} {{ location }}",
        )
        self.print_labels("where", boxes=[self.box.code])
        post(self.client, f"/api/boxes/{self.box.code}/move", {"location_id": self.unit.id})
        self.assertEqual(self.changes(self.box_status()), [("Location", "Garage › Shelf", "Garage › Tool unit")])

    def test_renaming_an_ancestor_flags_what_prints_its_name(self):
        drawer = Location.objects.create(name="Drawer", kind="drawer", parent=self.unit, position=1)
        inner = Box.objects.create(name="Screws", location=drawer, position=1)
        template = LabelTemplate.objects.create(
            slug="where", name="Where", page_width_mm=100, page_height_mm=150, label_width_mm=100, label_height_mm=150,
            html="{{ name }} {{ location }} {{ position_in }}",
        )
        self.print_labels("where", boxes=[inner.code], locations=[drawer.code])
        self.assertEqual(self.box_status(inner)["state"], "current")
        self.assertEqual(self.location_status(drawer)["state"], "current")
        put(self.client, f"/api/locations/{self.garage.id}", {"name": "Shed"})
        self.assertEqual(
            self.changes(self.box_status(inner)),
            [("Location", "Garage › Tool unit › Drawer", "Shed › Tool unit › Drawer")],
        )
        self.assertEqual(self.changes(self.location_status(drawer)), [("Location", "Garage › Tool unit", "Shed › Tool unit")])
        put(self.client, f"/api/locations/{self.unit.id}", {
            "name": "Cabinet", "kind": "unit", "parent_id": self.garage.id, "grid_columns": 3, "grid_rows": 3,
        })
        self.assertIn(("Position in", "Tool unit", "Cabinet"), self.changes(self.location_status(drawer)))

    def test_what_is_behind_changing(self):
        back = Location.objects.create(name="Back", kind="other", parent=self.garage, grid_columns=3, grid_rows=3)
        self.unit.behind = back
        self.unit.save()
        self.print_labels(boxes=[self.box.code])
        Box.objects.create(name="Washers", location=back, position=4)
        self.assertEqual(self.changes(self.box_status()), [("Behind", "", "Washers")])

    def test_editing_or_deleting_the_template(self):
        self.print_labels(boxes=[self.box.code])
        self.full.name = "Renamed"  # does not change what it prints
        self.full.save()
        self.assertEqual(self.box_status()["state"], "current")
        self.full.css += "\n.full .name { font-size: 28pt; }"
        self.full.save()
        status = self.box_status()
        self.assertEqual((status["state"], status["template_changed"], status["changes"]), ("outdated", True, []))
        self.print_labels(boxes=[self.box.code])
        self.assertEqual(self.box_status()["state"], "current")

        self.full.delete()
        status = self.box_status()
        self.assertEqual((status["state"], status["template_changed"]), ("outdated", True))
        self.assertEqual((status["template"], status["template_name"], status["template_exists"]), ("100x150-full", "Renamed", False))

    def test_a_field_gone_from_labels_is_ignored(self):
        self.print_labels(boxes=[self.box.code])
        LabelPrint.objects.filter(box=self.box).update(fields={**self.box.label_print.fields, "colour": "red"})
        self.assertEqual(self.box_status()["state"], "current")

    def test_deleting_the_box_deletes_its_print(self):
        self.print_labels(boxes=[self.box.code])
        self.client.delete(f"/api/boxes/{self.box.code}")
        self.assertFalse(LabelPrint.objects.exists())

    def test_seeding_again_flags_nothing(self):
        self.print_labels(boxes=[self.box.code])
        call_command("seed_label_templates", stdout=StringIO())
        call_command("seed_label_templates", "--reset", stdout=StringIO())
        self.assertEqual(self.box_status()["state"], "current")
        LabelTemplate.objects.filter(slug="100x150-full").update(css="edited")
        call_command("seed_label_templates", "--reset", stdout=StringIO())
        self.assertEqual(self.box_status()["state"], "outdated")

    def test_only_the_print_endpoint_records(self):
        render_label_html(self.full, [box_label(self.box)], [])
        self.client.get(f"/api/boxes/{self.box.code}")
        self.client.get("/api/label-status")
        self.assertFalse(LabelPrint.objects.exists())

    def test_list_of_labels_to_print(self):
        self.unit.default_label_template = self.squares
        self.unit.save()
        drawer = Location.objects.create(name="Drawer", kind="drawer", parent=self.unit, position=1)
        printed = Box.objects.create(name="Printed", location=self.unit, position=5)
        self.print_labels(boxes=[self.box.code, printed.code], locations=[drawer.code])
        patch(self.client, f"/api/boxes/{self.box.code}", {"position": 9})
        with self.assertNumQueries(6):  # session and user, then templates, locations, boxes, prints
            listed = self.client.get("/api/label-status").json()
        self.assertEqual(
            [(l["type"], l["name"], l["state"]) for l in listed],
            [("box", "Fuses", "outdated"), ("location", "Garage", "never"), ("location", "Tool unit", "never")],
        )
        fuses = listed[0]
        self.assertEqual(
            (fuses["code"], fuses["location_path"], fuses["template"], fuses["default_template"]),
            (self.box.code, "Garage › Tool unit", "100x150-full", "100x150-6up"),
        )
        self.assertEqual([(c["label"], c["was"], c["now"]) for c in fuses["changes"]], [("Position", "A2", "C3")])
        self.assertIsNone(listed[1]["default_template"])

        self.print_labels(boxes=[self.box.code], locations=[self.garage.code, self.unit.code])
        self.assertEqual(self.client.get("/api/label-status").json(), [])
        self.assertEqual(Client().get("/api/label-status").status_code, 401)


def fake_label_pdf(template, labels, used=None):
    """A blank PDF of the template's page size, after rendering the HTML (WeasyPrint needs Pango)."""
    import pypdfium2 as pdfium

    render_label_html(template, labels, used)
    doc = pdfium.PdfDocument.new()
    pt = 72 / 25.4
    doc.new_page(float(template.page_width_mm) * pt, float(template.page_height_mm) * pt)
    out = BytesIO()
    doc.save(out)
    doc.close()
    return out.getvalue()


class LabelPreviewTests(TestCase):
    """The preview is page 1 of the PDF, made the same way, and never counts as printing."""

    def setUp(self):
        self.client = Client()
        User = get_user_model()
        self.user = User.objects.create_user("sam", password="correct horse battery")
        self.client.login(username="sam", password="correct horse battery")
        call_command("seed_label_templates", stdout=StringIO())
        self.unit = Location.objects.create(name="Tool unit", kind="unit", grid_columns=3, grid_rows=3)
        self.boxes = [Box.objects.create(name=f"Box {i}", location=self.unit, position=i + 1) for i in range(5)]
        render = mock.patch("inventory.labels.render_label_pdf", side_effect=fake_label_pdf)
        self.render = render.start()
        self.addCleanup(render.stop)

    def preview(self, template="100x150-full", boxes=(), locations=(), client=None):
        query = "&".join([f"template={template}", *(f"codes={c}" for c in boxes), *(f"locations={c}" for c in locations)])
        return (client or self.client).get(f"/api/labels/preview?{query}")

    def inline(self, client=None, **template):
        definition = {
            "page_width_mm": 100, "page_height_mm": 150, "label_width_mm": 100, "label_height_mm": 50,
            "html": "<b>{{ name }}</b> {{ position_text }}", "css": "b { color: red }", **template,
        }
        body = {"template": definition, "codes": [b.code for b in self.boxes], "locations": [self.unit.code]}
        return post(client or self.client, "/api/labels/preview", body)

    def staff_client(self, perm=True):
        user = get_user_model().objects.create_user("ed", password="correct horse battery", is_staff=True)
        if perm:
            from django.contrib.auth.models import Permission

            user.user_permissions.add(Permission.objects.get(codename="change_labeltemplate"))
        client = Client()
        client.login(username="ed", password="correct horse battery")
        return client

    def test_preview_is_the_first_page_as_png(self):
        codes = [b.code for b in self.boxes]
        r = self.preview("100x150-3up", codes, [self.unit.code])
        self.assertEqual(r.status_code, 200, r.content)
        data = r.json()
        self.assertEqual((data["labels"], data["pages"]), (6, 2))
        self.assertEqual((data["page_width_mm"], data["page_height_mm"]), (100, 150))
        self.assertTrue(data["image"].startswith("data:image/png;base64,"))
        png = Image.open(BytesIO(base64.b64decode(data["image"].split(",", 1)[1])))
        self.assertEqual(png.size, (data["width_px"], data["height_px"]))
        self.assertEqual(max(png.size), 1200)
        self.assertAlmostEqual(png.width / png.height, 100 / 150, places=2)
        # Only the first page's labels are rendered, with the same template and label data as the PDF.
        template, labels = self.render.call_args.args
        self.assertEqual(template.slug, "100x150-3up")
        self.assertEqual([l.name for l in labels], ["Box 0", "Box 1", "Box 2"])
        self.assertEqual(labels[1].position, "B1")

    def test_landscape_template_gives_a_landscape_picture(self):
        data = self.preview("150x100-2up", [self.boxes[0].code]).json()
        self.assertGreater(data["width_px"], data["height_px"])
        self.assertEqual((data["pages"], data["labels"]), (1, 1))

    def test_previewing_never_records_a_print(self):
        self.assertEqual(self.preview("100x150-full", [self.boxes[0].code], [self.unit.code]).status_code, 200)
        self.assertEqual(self.inline(client=self.staff_client()).status_code, 200)
        self.assertFalse(LabelPrint.objects.exists())
        self.assertEqual(self.client.get(f"/api/boxes/{self.boxes[0].code}").json()["label_status"]["state"], "never")
        # Opening the PDF still does.
        with mock.patch("inventory.api.render_label_pdf", side_effect=fake_label_pdf):
            r = self.client.get(f"/api/labels.pdf?template=100x150-full&codes={self.boxes[0].code}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(LabelPrint.objects.count(), 1)

    def test_same_checks_as_the_pdf(self):
        code = self.boxes[0].code
        self.assertEqual(self.client.get(f"/api/labels/preview?codes={code}").status_code, 422)
        self.assertEqual(self.preview("nope", [code]).status_code, 404)
        self.assertEqual(self.preview("100x150-full").status_code, 400)
        self.assertEqual(self.preview("100x150-full", ["ZZZZZ"]).status_code, 400)
        self.assertEqual(self.preview("100x150-full", [code.lower()]).status_code, 200)
        self.assertEqual(self.preview("100x150-full", [code], client=Client()).status_code, 401)

    def test_a_broken_saved_template_says_so(self):
        LabelTemplate.objects.filter(slug="100x150-full").update(html="{% if %}")
        r = self.preview("100x150-full", [self.boxes[0].code])
        self.assertEqual(r.status_code, 400)
        self.assertIn("template has an error", r.json()["detail"])

    def test_inline_template_is_for_those_who_may_edit_templates(self):
        self.assertEqual(self.inline().status_code, 403)
        self.assertEqual(self.inline(client=self.staff_client(perm=False)).status_code, 403)
        self.assertEqual(self.inline(client=Client()).status_code, 401)
        admin = get_user_model().objects.create_superuser("root", password="correct horse battery")
        client = Client()
        client.force_login(admin)
        self.assertEqual(self.inline(client=client).status_code, 200)

    def test_inline_template_is_rendered_as_given(self):
        r = self.inline(client=self.staff_client(), page_width_mm=150, page_height_mm=100.04, label_width_mm=75)
        self.assertEqual(r.status_code, 200, r.content)
        data = r.json()
        # 2 × 2 labels a page: 5 boxes and a location make 2 pages.
        self.assertEqual((data["labels"], data["pages"], data["page_height_mm"]), (6, 2, 100))
        self.assertGreater(data["width_px"], data["height_px"])
        template, labels = self.render.call_args.args
        self.assertIsNone(template.pk)
        self.assertEqual((template.per_page, len(labels)), (4, 4))
        self.assertEqual(template.css, "b { color: red }")
        self.assertIn("<b>Box 0</b> Slot A1 in Tool unit", render_label_html(template, labels[:1]))
        self.assertFalse(LabelTemplate.objects.filter(name="Preview").exists())

    def test_inline_template_is_checked(self):
        client = self.staff_client()
        self.assertEqual(self.inline(client=client, page_width_mm=0).status_code, 422)
        self.assertEqual(self.inline(client=client, label_height_mm=5000).status_code, 422)
        self.assertEqual(self.inline(client=client, html="x" * 100_001).status_code, 422)
        r = self.inline(client=client, html="{% for %}")
        self.assertEqual(r.status_code, 400)
        self.assertIn("template has an error", r.json()["detail"])
        r = post(client, "/api/labels/preview", {"template": {"page_width_mm": 1, "page_height_mm": 1,
                 "label_width_mm": 1, "label_height_mm": 1, "html": "x"}})
        self.assertEqual(r.status_code, 400)  # nothing to print


class FirstPagePngTests(TestCase):
    def test_rasterises_page_one_at_the_longest_side(self):
        import pypdfium2 as pdfium

        from .labels import first_page_png

        doc = pdfium.PdfDocument.new()
        doc.new_page(150 * 72 / 25.4, 100 * 72 / 25.4)
        doc.new_page(10, 10)
        out = BytesIO()
        doc.save(out)
        png, width, height = first_page_png(out.getvalue(), max_px=600)
        self.assertEqual(width, 600)
        self.assertAlmostEqual(height, 400, delta=1)  # PDFium rounds the page up to whole pixels
        image = Image.open(BytesIO(png))
        self.assertEqual((image.size, image.mode, image.getpixel((5, 5))), ((width, height), "L", 255))


def _weasyprint_available() -> bool:
    try:
        import weasyprint  # noqa: F401
    except OSError:  # Pango missing (see the README)
        return False
    return True


def text_el(id="t", text="{name}", **style):
    return {"id": id, "type": "text", "x": 5, "y": 5, "w": 40, "h": 10, "text": text, **style}


def design(name="My design", elements=None, **sizes):
    return {
        "name": name, "page_width_mm": 100, "page_height_mm": 150, "label_width_mm": 100, "label_height_mm": 50,
        "layout": {"elements": elements if elements is not None else [text_el()]}, **sizes,
    }


class LabelLayoutTests(TestCase):
    """Designs from the label editor become a template's html and css, safely."""

    def setUp(self):
        self.unit = Location.objects.create(name="Tool unit", kind="unit", grid_columns=3, grid_rows=3)
        self.box = Box.objects.create(name="Fuses <b>&", description="Glass", location=self.unit, position=4)
        self.loose = Box.objects.create(name="Loose")

    def template(self, elements):
        return LabelTemplate.objects.create(
            slug="d", name="D", page_width_mm=100, page_height_mm=150, label_width_mm=100, label_height_mm=50,
            html="", layout={"elements": elements},
        )

    def html(self, template, box=None):
        return render_label_html(template, [box_label(box or self.box)])

    def test_placeholders_print_the_fields_escaped(self):
        t = self.template([text_el(text="{name} in {position_text}: {nope}")])
        html = self.html(t)
        self.assertIn("Fuses &lt;b&gt;&amp; in Slot A2 in Tool unit: &#123;nope&#125;", html)

    def test_fixed_text_never_reaches_the_template_language(self):
        hostile = '{{ url }} {% include "x" %} {# c #} {{ {name} }} </div><script>alert(1)</script> {%  load static %}'
        t = self.template([text_el(text=hostile)])
        self.assertNotIn("{{ url", t.html)
        self.assertNotIn("{%", t.html)  # no tags at all: nothing is hidden when empty
        self.assertNotIn("{#", t.html)
        html = self.html(t)  # renders: an {% include %} or {% load %} that ran would raise here
        self.assertNotIn(self.box.url, html)
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;/div&gt;&lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertIn("&#123;&#123; url &#125;&#125; &#123;% include &quot;x&quot; %&#125;", html)
        # A placeholder inside braces still prints the field, with literal braces around it.
        self.assertIn("&#123;&#123; Fuses &lt;b&gt;&amp; &#125;&#125;", html)

    def test_hide_when_empty(self):
        t = self.template([
            text_el("p", "{position}", hide_when_empty="position"),
            text_el("n", "Name: {name}"),
        ])
        self.assertIn(">A2<", self.html(t))
        loose = self.html(t, self.loose)
        self.assertNotIn("el0", loose.split("</style>")[1])
        self.assertIn("Name: Loose", loose)

    def test_positions_sizes_and_styles(self):
        t = self.template([
            {"id": "q", "type": "qr", "x": 1.04, "y": 2.06, "w": 30, "h": 40},
            text_el(font_size=12.34, bold=True, align="center", valign="middle", wrap=False, mono=True,
                    border=0.6, radius=2, padding=1, invert=True, letter_spacing=2, uppercase=True, italic=True),
            {"id": "b", "type": "box", "x": 0, "y": 20, "w": 100, "h": 0.3, "border": 0, "fill": True},
        ])
        self.assertEqual(t.layout["elements"][0]["x"], 1.0)  # stored to 0.1 mm
        self.assertEqual(t.layout["elements"][0]["y"], 2.1)
        css = t.css
        self.assertIn(".el0 { left: 1mm; top: 2.1mm; width: 30mm; height: 40mm; }", css)
        # The QR is the largest square that fits, centred.
        self.assertIn(".el0 img { position: absolute; display: block; left: 0mm; top: 5mm; width: 30mm; height: 30mm; }", css)
        for rule in ["font-size: 12.3pt", "font-weight: bold", "text-align: center", "justify-content: center",
                     "border: 0.6mm solid #000", "border-radius: 2mm", "padding: 1mm", "background: #000; color: #fff",
                     '"DejaVu Sans Mono"', "letter-spacing: 2pt", "text-transform: uppercase", "font-style: italic"]:
            self.assertIn(rule, css)
        self.assertIn(".el1 > div { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }", css)
        self.assertIn(".el2 { left: 0mm; top: 20mm; width: 100mm; height: 0.3mm; background: #000; }", css)
        self.assertIn('<img src="data:image/svg+xml', self.html(t))

    def test_edits_regenerate_and_count_as_changing_the_template(self):
        t = self.template([text_el()])
        before = t.updated_at
        t.name = "Renamed"
        t.save()
        self.assertEqual(t.updated_at, before)
        t.layout["elements"][0]["font_size"] = 20
        t.save()
        self.assertIn("font-size: 20pt", t.css)
        self.assertGreater(t.updated_at, before)

    def test_invalid_layouts(self):
        from pydantic import ValidationError as LayoutError

        from .label_layout import render_layout

        bad = [
            [{"id": "x", "type": "image", "x": 0, "y": 0, "w": 1, "h": 1}],
            [text_el(w=0)],
            [text_el(x=-1)],
            [text_el(x=float("nan"))],
            [text_el(y=float("inf"))],
            [text_el(x=1001)],
            [text_el(text="x" * 501)],
            [text_el(font_size=500)],
            [text_el(hide_when_empty="url")],
            [text_el(colour="red")],
            [text_el(id="a b")],
            [text_el("a"), text_el("a")],
            [text_el(str(i)) for i in range(101)],
        ]
        for elements in bad:
            with self.subTest(elements=str(elements)[:80]), self.assertRaises(LayoutError):
                render_layout({"elements": elements})
        t = LabelTemplate(slug="x", name="x", page_width_mm=1, page_height_mm=1, label_width_mm=1, label_height_mm=1,
                          html="", layout={"elements": [text_el(w=0)]})
        with self.assertRaises(ValidationError):
            t.clean()

    def test_seeding_never_touches_a_design(self):
        call_command("seed_label_templates", stdout=StringIO())
        LabelTemplate.objects.filter(slug="100x150-full").update(layout={"elements": []}, html="", css="")
        call_command("seed_label_templates", "--reset", stdout=StringIO())
        full = LabelTemplate.objects.get(slug="100x150-full")
        self.assertEqual((full.layout, full.html), ({"elements": []}, ""))
        self.assertNotEqual(LabelTemplate.objects.get(slug="100x150-3up").html, "")


class LabelDesignApiTests(TestCase):
    def setUp(self):
        call_command("seed_label_templates", stdout=StringIO())
        User = get_user_model()
        self.admin = User.objects.create_superuser("root", password="correct horse battery")
        self.client = Client()
        self.client.force_login(self.admin)
        self.plain = Client()
        self.plain.force_login(User.objects.create_user("sam", password="correct horse battery"))
        self.unit = Location.objects.create(name="Tool unit", kind="unit", grid_columns=3, grid_rows=3)
        self.box = Box.objects.create(name="Fuses", description="Glass", location=self.unit, position=4)

    def create(self, **kw):
        r = post(self.client, "/api/label-templates", design(**kw))
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def test_session_says_who_may_design(self):
        self.assertTrue(self.client.get("/api/auth/session").json()["can_edit_label_templates"])
        self.assertFalse(self.plain.get("/api/auth/session").json()["can_edit_label_templates"])
        self.assertFalse(Client().get("/api/auth/session").json()["can_edit_label_templates"])

    def test_create_read_update_duplicate_delete(self):
        made = self.create(name="Drawer labels!")
        self.assertEqual((made["slug"], made["has_layout"], made["per_page"]), ("drawer-labels", True, 3))
        self.assertEqual(made["layout"]["elements"][0]["font_size"], 10)  # defaults filled in
        again = self.create(name="Drawer labels")
        self.assertEqual(again["slug"], "drawer-labels-2")
        # A built-in's slug is never taken, even once that built-in is gone.
        LabelTemplate.objects.filter(slug="100x150-full").delete()
        self.assertEqual(self.create(name="100x150 full")["slug"], "100x150-full-2")

        got = self.client.get("/api/label-templates/drawer-labels").json()
        self.assertEqual(got["layout"], made["layout"])
        listed = {t["slug"]: t for t in self.client.get("/api/label-templates").json()}
        self.assertTrue(listed["drawer-labels"]["has_layout"])
        self.assertFalse(listed["100x150-3up"]["has_layout"])

        body = design(name="Renamed", elements=[text_el(text="{code}", bold=True)], label_height_mm=75)
        r = put(self.client, "/api/label-templates/drawer-labels", body)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()["slug"], r.json()["name"], r.json()["per_page"]), ("drawer-labels", "Renamed", 2))
        stored = LabelTemplate.objects.get(slug="drawer-labels")
        self.assertIn("{{ code }}", stored.html)
        self.assertIn("font-weight: bold", stored.css)

        copy = post(self.client, "/api/label-templates/drawer-labels/duplicate").json()
        self.assertEqual((copy["slug"], copy["name"], copy["layout"]), ("copy-of-renamed", "Copy of Renamed", r.json()["layout"]))

        self.unit.default_label_template = stored
        self.unit.save()
        self.assertEqual(self.client.get("/api/label-templates/drawer-labels").json()["default_for"], 1)
        listed = {t["slug"]: t for t in self.client.get("/api/label-templates").json()}
        self.assertEqual((listed["drawer-labels"]["default_for"], listed["copy-of-renamed"]["default_for"]), (1, 0))
        self.assertEqual(self.client.delete("/api/label-templates/drawer-labels").status_code, 204)
        self.unit.refresh_from_db()
        self.assertIsNone(self.unit.default_label_template)

    def test_hand_written_templates_are_left_to_admin(self):
        for r in [
            put(self.client, "/api/label-templates/100x150-3up", design()),
            post(self.client, "/api/label-templates/100x150-3up/duplicate"),
            self.client.delete("/api/label-templates/100x150-3up"),
        ]:
            self.assertEqual(r.status_code, 409)
            self.assertIn("Admin", r.json()["detail"])
        self.assertTrue(LabelTemplate.objects.filter(slug="100x150-3up", layout__isnull=True).exists())
        self.assertIsNone(self.client.get("/api/label-templates/100x150-3up").json()["layout"])

    def test_only_template_editors_may_write_or_read_designs(self):
        slug = self.create()["slug"]
        for r in [
            post(self.plain, "/api/label-templates", design()),
            put(self.plain, f"/api/label-templates/{slug}", design()),
            post(self.plain, f"/api/label-templates/{slug}/duplicate"),
            self.plain.delete(f"/api/label-templates/{slug}"),
            self.plain.get(f"/api/label-templates/{slug}"),
        ]:
            self.assertEqual(r.status_code, 403)
        self.assertEqual(self.plain.get("/api/label-templates").status_code, 200)
        self.assertEqual(post(Client(), "/api/label-templates", design()).status_code, 401)
        self.assertEqual(LabelTemplate.objects.filter(layout__isnull=False).count(), 1)

    def test_checks(self):
        self.assertEqual(post(self.client, "/api/label-templates", design(name="  ")).status_code, 400)
        r = post(self.client, "/api/label-templates", design(label_width_mm=120))
        self.assertEqual(r.status_code, 400)
        self.assertIn("larger than the page", r.json()["detail"])
        r = post(self.client, "/api/label-templates", design(elements=[text_el(font_size=999)]))
        self.assertEqual(r.status_code, 422)
        self.assertEqual(r.json()["detail"][0]["loc"][-3:], [0, "text", "font_size"])
        self.assertEqual(post(self.client, "/api/label-templates", design(elements=[{"id": "a", "type": "x"}])).status_code, 422)
        self.assertEqual(put(self.client, "/api/label-templates/nope", design()).status_code, 404)
        self.assertFalse(LabelTemplate.objects.filter(layout__isnull=False).exists())

    def test_printing_a_design_records_what_it_reads_and_edits_flag_it(self):
        slug = self.create(elements=[
            {"id": "q", "type": "qr", "x": 0, "y": 0, "w": 30, "h": 30},
            text_el("n", "{name}"),
            text_el("p", "{position} in {position_in}", hide_when_empty="behind"),
        ])["slug"]
        with mock.patch("inventory.api.render_label_pdf", side_effect=fake_label_pdf):
            self.assertEqual(self.client.get(f"/api/labels.pdf?template={slug}&codes={self.box.code}").status_code, 200)
        # Nothing is behind, so the hidden text's fields were never read; its test was.
        self.assertEqual(self.box.label_print.fields, {"url": self.box.url, "name": "Fuses", "behind": ""})
        status = lambda: self.client.get(f"/api/boxes/{self.box.code}").json()["label_status"]
        self.assertEqual(status()["state"], "current")
        patch(self.client, f"/api/boxes/{self.box.code}", {"description": "Ceramic"})  # not on this design
        self.assertEqual(status()["state"], "current")
        r = put(self.client, f"/api/label-templates/{slug}", design(name="New name", elements=self.box.label_print.template.layout["elements"]))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(status()["state"], "current")  # a rename prints nothing different
        layout = LabelTemplate.objects.get(slug=slug).layout
        layout["elements"][1]["x"] = 6
        put(self.client, f"/api/label-templates/{slug}", design(elements=layout["elements"]))
        self.assertEqual((status()["state"], status()["template_changed"]), ("outdated", True))

    def test_preview_of_a_layout_and_of_one_label(self):
        boxes = [Box.objects.create(name=f"Box {i}") for i in range(4)]
        body = {
            "template": {**{k: v for k, v in design().items() if k != "name"}},
            "codes": [b.code for b in boxes],
        }
        body["template"]["layout"] = {"elements": [text_el(text="<{name}>")]}
        with mock.patch("inventory.labels.render_label_pdf", side_effect=fake_label_pdf) as render:
            r = post(self.client, "/api/labels/preview", body)
            self.assertEqual(r.status_code, 200, r.content)
            self.assertEqual((r.json()["pages"], r.json()["page_height_mm"]), (2, 150))
            template, labels = render.call_args.args
            self.assertIn("&lt;{{ name }}&gt;", template.html)
            self.assertEqual(len(labels), 3)

            r = post(self.client, "/api/labels/preview", {**body, "single": True})
            data = r.json()
            self.assertEqual((data["pages"], data["labels"], data["page_width_mm"], data["page_height_mm"]), (1, 1, 100, 50))
            self.assertAlmostEqual(data["width_px"] / data["height_px"], 2, places=1)
            self.assertEqual(max(data["width_px"], data["height_px"]), 1600)
            template, labels = render.call_args.args
            self.assertEqual((template.page_width_mm, template.page_height_mm, template.per_page), (100, 50, 1))
            self.assertEqual([l.name for l in labels], ["Box 0"])

            body["template"]["layout"] = {"elements": [text_el(w=-3)]}
            self.assertEqual(post(self.client, "/api/labels/preview", body).status_code, 422)
            self.assertEqual(post(self.plain, "/api/labels/preview", {**body, "single": True}).status_code, 422)
            body["template"]["layout"] = {"elements": []}
            self.assertEqual(post(self.plain, "/api/labels/preview", body).status_code, 403)


def _guides(html):
    """(vertical?, left, top, width, height) in mm of each cutting guide in a page's HTML, in order."""
    found = re.findall(r'<img class="cut"[^>]*style="left: ([\d.]+)mm; top: ([\d.]+)mm; width: ([\d.]+)mm; height: ([\d.]+)mm"', html)
    return [(float(h) > float(w), *map(float, (l, t, w, h))) for l, t, w, h in found]


class CuttingGuideTests(TestCase):
    """The faint line between neighbouring labels on one page, drawn by the page for every template."""

    def template(self, pw, ph, lw, lh, html="<b>{{ name }}</b>", css=""):
        return LabelTemplate(slug="t", name="t", page_width_mm=pw, page_height_mm=ph, label_width_mm=lw,
                             label_height_mm=lh, html=html, css=css)

    def labels(self, n):
        return [Label(f"Box {i}", "", "K7M2Q", "https://x.example/box/K7M2Q", "") for i in range(n)]

    def pages(self, html):
        return html.split('<div class="page">')[1:]

    def test_only_between_labels_and_only_where_both_cells_hold_one(self):
        from .labels import GUIDE_WIDTH_MM

        half = GUIDE_WIDTH_MM / 2
        six = self.template(100, 150, 50, 50)  # 2 × 3
        # A full page: one vertical run down the middle, two horizontal runs across, none on the edges.
        full, partial = self.pages(render_label_html(six, self.labels(11)))
        self.assertEqual(_guides(full), [
            (True, 50 - half, 0, GUIDE_WIDTH_MM, 150),
            (False, 0, 50 - half, 100, GUIDE_WIDTH_MM),
            (False, 0, 100 - half, 100, GUIDE_WIDTH_MM),
        ])
        # Five labels: the empty sixth cell gets no line beside it or above it.
        self.assertEqual(_guides(partial), [
            (True, 50 - half, 0, GUIDE_WIDTH_MM, 100),
            (False, 0, 50 - half, 100, GUIDE_WIDTH_MM),
            (False, 0, 100 - half, 50, GUIDE_WIDTH_MM),
        ])
        # Every guide lies inside the page, its middle on a line between cells, never on the page's edge.
        for vertical, left, top, w, h in _guides(full):
            middle = left + half if vertical else top + half
            self.assertIn(round(middle, 3), (50.0,) if vertical else (50.0, 100.0))
            self.assertTrue(0 <= left and left + w <= 100 and 0 <= top and top + h <= 150)
        # Three strips: lines between them only; one label alone on a page: none, and no guide CSS either way.
        strips = render_label_html(self.template(100, 150, 100, 50), self.labels(3))
        self.assertEqual([(v, t) for v, _, t, _, _ in _guides(strips)], [(False, 50 - half), (False, 100 - half)])
        self.assertEqual(_guides(render_label_html(six, self.labels(1))), [])
        one_up = render_label_html(self.template(100, 150, 100, 150), self.labels(3))
        self.assertEqual(_guides(one_up), [])
        self.assertNotIn("img.cut", one_up)

    def test_designs_get_them_too_and_built_ins_no_longer_draw_their_own(self):
        designed = LabelTemplate.objects.create(slug="d", **design(elements=[text_el()]))  # 100×150, 100×50 strips
        self.assertEqual(len(_guides(render_label_html(designed, self.labels(3)))), 2)
        for slug, name, pw, ph, lw, lh, html, css in TEMPLATES:
            self.assertNotRegex(css, r"\.label\s*\{[^}]*border", slug)

    @skipUnless(_weasyprint_available(), "WeasyPrint needs Pango")
    def test_guides_leave_every_label_exactly_where_it_was(self):
        """Laid out with and without the guides, every box inside every label has the same place and size."""
        from weasyprint import HTML

        from . import labels as labels_module
        from .labels import label_url_fetcher

        call_command("seed_label_templates", stdout=StringIO())
        designed = LabelTemplate.objects.create(slug="d", **design(elements=[text_el()], label_width_mm=50))

        def geometry(template, n):
            document = HTML(string=render_label_html(template, self.labels(n)), url_fetcher=label_url_fetcher()).render()
            found = []

            def walk(box, inside):
                inside = inside or "label" in (box.element.get("class", "").split() if box.element is not None else [])
                if inside:
                    found.append((box.element_tag, round(box.position_x, 3), round(box.position_y, 3),
                                  round(box.width or 0, 3), round(box.height or 0, 3)))
                for child in getattr(box, "children", []):
                    walk(child, inside)

            for page in document.pages:
                walk(page._page_box, False)
            return found

        for template in [*LabelTemplate.objects.filter(slug__in=[t[0] for t in TEMPLATES]), designed]:
            n = template.per_page
            with self.subTest(template=template.slug):
                with_guides = geometry(template, n)
                self.assertEqual(len(_guides(render_label_html(template, self.labels(n)))) > 0, n > 1)
                with mock.patch.object(labels_module, "page_guides", return_value=""), \
                     mock.patch.object(labels_module, "GUIDE_CSS", ""):
                    without = geometry(template, n)
                self.assertGreater(len(without), n)
                self.assertEqual(with_guides, without)

    @skipUnless(_weasyprint_available(), "WeasyPrint needs Pango")
    def test_the_guide_survives_a_1_bit_203_dpi_print_as_short_regular_dashes(self):
        import pypdfium2 as pdfium

        from .labels import render_label_pdf

        pdf = render_label_pdf(self.template(100, 150, 50, 50, html=""), self.labels(6))
        doc = pdfium.PdfDocument(pdf)
        image = doc[0].render(scale=203 / 72, fill_color=(255, 255, 255, 255)).to_pil().convert("L")
        doc.close()
        dots = image.point(lambda v: 255 if v < 128 else 0).load()  # 1-bit, as a thermal printer's driver thresholds it
        x0 = round(50 * 203 / 25.4)
        column = [any(dots[x, y] for x in range(x0 - 3, x0 + 4)) for y in range(40, 360)]
        widths = {sum(1 for x in range(x0 - 3, x0 + 4) if dots[x, y]) for y in range(40, 360)} - {0}
        dashes, gaps, run, last = [], [], 0, column[0]
        for on in column + [not column[-1]]:
            if on == last:
                run += 1
                continue
            (dashes if last else gaps).append(run)
            run, last = 1, on
        dashes, gaps = dashes[1:-1], gaps[1:-1]  # the ends may be cut off
        self.assertGreater(len(dashes), 15)
        self.assertLessEqual(widths, {1, 2})  # about one printer dot wide
        self.assertTrue(all(2 <= d <= 3 for d in dashes), dashes)  # 0.3 mm
        self.assertTrue(all(11 <= g <= 13 for g in gaps), gaps)  # 1.5 mm
        # No line along the page's outer edges: at most the end of a guide that runs up to one.
        self.assertLessEqual(sum(1 for x in (0, 1, image.width - 2, image.width - 1) for y in range(image.height) if dots[x, y]), 8)
        self.assertLessEqual(sum(1 for y in (0, 1, image.height - 2, image.height - 1) for x in range(image.width) if dots[x, y]), 8)


@skipUnless(_weasyprint_available(), "WeasyPrint needs Pango")
class LabelRenderingSafetyTests(TestCase):
    """Rendering labels only ever loads data: URIs, whatever the template asks for."""

    def template(self, html):
        return LabelTemplate(slug="t", name="t", page_width_mm=50, page_height_mm=50, label_width_mm=50,
                             label_height_mm=50, html=html, css="")

    def red_pixels(self, pdf):
        from .labels import first_page_png

        png, _, _ = first_page_png(pdf, max_px=200)
        image = Image.open(BytesIO(png)).convert("RGB")
        return sum(1 for r, g, b in image.getdata() if r > 200 and g < 80 and b < 80)

    def test_files_and_the_network_are_never_fetched(self):
        from .labels import render_label_pdf

        with tempfile.NamedTemporaryFile(suffix=".png") as f:
            Image.new("RGB", (50, 50), "red").save(f, "PNG")
            f.flush()
            label = box_label(Box.objects.create(name="x"))
            style = 'style="width:40mm;height:40mm;display:block"'
            # The same picture as a data: URI does show, so the check below can see one.
            data = "data:image/png;base64," + base64.b64encode(open(f.name, "rb").read()).decode()
            self.assertGreater(self.red_pixels(render_label_pdf(self.template(f'<img src="{data}" {style}>'), [label])), 1000)
            with mock.patch("socket.create_connection", side_effect=AssertionError("network used")) as connect, \
                 mock.patch("urllib.request.FileHandler.file_open", side_effect=AssertionError("file read")) as file_open:
                for html in [
                    f'<img src="file://{f.name}" {style}>',
                    '<img src="file:///etc/passwd">',
                    f'<div style="background: url(file://{f.name}); width: 40mm; height: 40mm"></div>',
                    '<img src="http://127.0.0.1:9/x.png"><link rel="stylesheet" href="https://example.com/x.css">',
                ]:
                    with self.subTest(html=html):
                        self.assertEqual(self.red_pixels(render_label_pdf(self.template(html), [label])), 0)
                connect.assert_not_called()
                file_open.assert_not_called()

    def test_built_ins_still_show_their_qr_code(self):
        from .labels import first_page_png, render_label_pdf

        call_command("seed_label_templates", stdout=StringIO())
        label = box_label(Box.objects.create(name="x"))

        def dark(template):
            png, _, _ = first_page_png(render_label_pdf(template, [label]), max_px=300)
            return sum(1 for v in Image.open(BytesIO(png)).convert("L").getdata() if v < 100)

        for template in LabelTemplate.objects.all():
            with_qr = dark(template)
            template.html = template.html.replace("{{ qr }}", "")
            self.assertGreater(with_qr - dark(template), 500, template.slug)


def _zxing():
    try:
        import zxingcpp
    except ImportError:  # a dev dependency; the api image does not have it
        return None
    return zxingcpp


def _qr_image(qr_code, patch=None, fill=0, scale=8):
    """The code as a picture, from its modules, with the glyph's patch (if any) all light (fill=0) or all dark."""
    matrix = [list(row) for row in qr_code.matrix]
    if patch is not None:
        start, side = patch
        for r in range(start, start + side):
            for c in range(start, start + side):
                matrix[r][c] = fill
    n, border = len(matrix), 4
    image = Image.new("L", (n + 2 * border, n + 2 * border), 255)
    for r, row in enumerate(matrix):
        for c, v in enumerate(row):
            if v:
                image.putpixel((c + border, r + border), 0)
    return image.resize((image.width * scale, image.height * scale), Image.NEAREST)


QR_URLS = [
    "https://storage.example.com/box/K7M2Q",
    "https://storage.example.com/location/K7M2Q",
    "http://192.168.1.50:8088/box/K7M2Q",
    "http://storage.home.arpa:8088/location/K7M2Q",
]


class QrGlyphTests(TestCase):
    """A box or a map pin in the middle of the QR code, for templates that ask for one."""

    LABEL = Label(
        "Fuses", "Glass, 5x20", "K7M2Q", "https://storage.example.com/box/K7M2Q", "Garage",
        "B2", "Tool unit", "Slot B2 in Tool unit", "Back",
    )

    def test_without_the_glyph_nothing_changes(self):
        # Hashes of the output from before the glyph existed: every label printed so far stays the same.
        sha = lambda s: hashlib.sha256(s.encode()).hexdigest()
        self.assertEqual(sha(qr_data_uri(QR_URLS[0])), "ca51ffdc18009d4da351548c8434a6acab75b512a5c555dd1312ae662cd6484d")
        self.assertEqual(sha(qr_data_uri(QR_URLS[3])), "5b59c6ebec358f7d9b4dfd1f6bffb6ae4bc68ecb60a4c2964429cf333471ac5f")
        # The multi-up ones changed once since, deliberately: their own dashed borders gave way to the
        # page's cutting guides (and the CSS for those), which leaves the one-up template's output as it was.
        before = {
            "100x150-full": "2e1f83bc60e8dd456444e679d35b066c09ddb1a6623ec6ec53d2c27ac9090992",
            "100x150-3up": "2c975f2844007ac84324da0686999f9046c379d0667871c07644a0eb2de84fe8",
            "100x150-6up": "ee4f51162c783ac697a468922cf91a7b851831dc2f88e000fd7132eaf91d019a",
            "150x100-2up": "286d45fad35090c28c9eb44fba372aa7d5b45eac2529cc73fcd2f81f7d37e97c",
        }
        for slug, name, pw, ph, lw, lh, html, css in TEMPLATES:
            template = LabelTemplate(slug=slug, name=name, page_width_mm=pw, page_height_mm=ph,
                                     label_width_mm=lw, label_height_mm=lh, html=html, css=css)
            self.assertFalse(template.qr_glyph)
            self.assertEqual(sha(render_label_html(template, [self.LABEL])), before[slug], slug)

    def test_the_glyph_uses_level_q_and_a_patch_clear_of_function_patterns(self):
        for url in QR_URLS:
            for kind in ("box", "location"):
                code = qr.make(url, kind)
                # Q, or H where that fits in the same size; one version up from plain at most.
                self.assertIn(code.error, ("Q", "H"))
                self.assertEqual(code.version, 4)
                self.assertLessEqual(code.version - qr.make(url).version, 1)
                start, side = qr.patch_for(code)
                size = code.symbol_size(border=0)[0]
                self.assertEqual((start * 2 + side, side % 2), (size, 1))  # centred, whole modules
                self.assertLessEqual(side / size, 0.21)
                self.assertGreaterEqual(side, 5)
                self.assertIn(qr.GLYPHS[kind].replace(" ", "%20")[:20], qr_data_uri(url, kind))
        # Every version a glyph is tried at: the patch covers data modules only, or there is none.
        # From version 7 an alignment pattern sits in the very middle, so those codes go without.
        for length in range(5, 160, 2):
            code = qr.make("https://x.example/" + "a" * length, "box")
            patch = qr.patch_for(code)
            types = qr.module_types(code)
            if code.version >= 7:
                self.assertIsNone(patch, code.version)
                continue
            self.assertIsNotNone(patch, code.designator)
            start, side = patch
            for r in range(start - 1, start + side + 1):  # and a module round it, for good measure
                for c in range(start - 1, start + side + 1):
                    self.assertIn(types[r][c], (qr_consts.TYPE_DATA_DARK, qr_consts.TYPE_DATA_LIGHT), (code.version, r, c))
            # Even if every codeword it touches were wrong, the patch costs at most 40% of what each
            # Reed-Solomon block can correct, leaving the rest for smudges, blur and glare.
            damage = qr.patch_damage(code, start, side)
            for touched, correctable in zip(damage["touched"], damage["correctable"], strict=True):
                self.assertLessEqual(touched * 5, correctable * 2, (code.version, damage))

    def test_too_long_for_a_safe_patch_falls_back_to_the_plain_code(self):
        url = "https://a-really-quite-long-household-storage-domain.example.org/location/K7M2Q"
        self.assertGreaterEqual(qr.make(url, "location").version, 7)
        self.assertEqual(qr_data_uri(url, "location"), qr_data_uri(url))
        with self.assertRaises(ValueError):
            qr_data_uri(url, "teapot")

    @skipUnless(_zxing(), "zxing-cpp is a dev dependency")
    def test_glyph_codes_decode_to_the_same_url(self):
        zxingcpp = _zxing()
        for url in QR_URLS:
            code = qr.make(url, "box")
            patch = qr.patch_for(code)
            # Blank (as printed), and the worst case of the whole patch read as dark.
            for fill in (0, 1):
                with self.subTest(url=url, fill=fill):
                    found = zxingcpp.read_barcodes(_qr_image(code, patch, fill))
                    self.assertEqual([r.text for r in found], [url])

    def test_box_labels_get_the_box_and_location_labels_the_pin(self):
        unit = Location.objects.create(name="Tool unit", kind="unit")
        box = Box.objects.create(name="Fuses", location=unit)
        template = LabelTemplate(slug="t", name="t", page_width_mm=50, page_height_mm=50, label_width_mm=50,
                                 label_height_mm=50, html="<img src='{{ qr }}'>", css="")
        box_mark, pin_mark = (quote(qr.GLYPHS[k][:20], safe="") for k in ("box", "location"))
        plain = render_label_html(template, [box_label(box), location_label(unit)])
        self.assertNotIn(box_mark, plain)
        self.assertNotIn(pin_mark, plain)
        template.qr_glyph = True
        used = []
        boxed, pinned = (render_label_html(template, [label], used) for label in (box_label(box), location_label(unit)))
        self.assertIn(box_mark, boxed)
        self.assertNotIn(pin_mark, boxed)
        self.assertIn(pin_mark, pinned)
        self.assertNotIn(box_mark, pinned)
        # Reading {{ qr }} still records the url, and nothing about the glyph.
        self.assertEqual(used, [{"url": box.url}, {"url": unit.url}])

    def test_toggling_it_is_a_template_change(self):
        call_command("seed_label_templates", stdout=StringIO())
        template = LabelTemplate.objects.get(slug="100x150-6up")
        before = template.updated_at
        template.save()
        self.assertEqual(LabelTemplate.objects.get(pk=template.pk).updated_at, before)
        template.qr_glyph = True
        template.save(update_fields=["qr_glyph"])
        self.assertGreater(LabelTemplate.objects.get(pk=template.pk).updated_at, before)

        # Printed labels say the template changed, and --reset leaves the choice alone.
        box = Box.objects.create(name="Fuses")
        LabelPrint.objects.create(box=box, template=template, template_slug=template.slug, template_name=template.name,
                                  fields={"url": box.url})
        self.assertEqual(label_status(box)["state"], "current")
        template.qr_glyph = False
        template.save()
        status = label_status(Box.objects.get(pk=box.pk))
        self.assertEqual((status["state"], status["template_changed"]), ("outdated", True))
        LabelTemplate.objects.filter(pk=template.pk).update(qr_glyph=True)
        call_command("seed_label_templates", "--reset", stdout=StringIO())
        self.assertTrue(LabelTemplate.objects.get(pk=template.pk).qr_glyph)

    def test_api(self):
        call_command("seed_label_templates", stdout=StringIO())
        User = get_user_model()
        admin = Client()
        admin.force_login(User.objects.create_superuser("root", password="correct horse battery"))
        plain = Client()
        plain.force_login(User.objects.create_user("sam", password="correct horse battery"))
        box = Box.objects.create(name="Fuses")
        listed = {t["slug"]: t["qr_glyph"] for t in plain.get("/api/label-templates").json()}
        self.assertEqual(listed, {slug: False for slug, *_ in TEMPLATES})

        qr_el = {"id": "q", "type": "qr", "x": 0, "y": 0, "w": 30, "h": 30}
        made = post(admin, "/api/label-templates", design(elements=[qr_el], qr_glyph=True)).json()
        self.assertTrue(made["qr_glyph"])
        self.assertTrue(LabelTemplate.objects.get(slug=made["slug"]).qr_glyph)
        self.assertTrue(post(admin, f"/api/label-templates/{made['slug']}/duplicate").json()["qr_glyph"])
        updated = put(admin, f"/api/label-templates/{made['slug']}", design(elements=[qr_el]))
        self.assertFalse(updated.json()["qr_glyph"])  # leaving it out turns it off
        self.assertEqual(post(plain, "/api/label-templates", design(qr_glyph=True)).status_code, 403)
        self.assertEqual(put(plain, f"/api/label-templates/{made['slug']}", design(qr_glyph=True)).status_code, 403)

        # Previews honour it: saved templates, and unsaved ones (also as a single label).
        LabelTemplate.objects.filter(slug="100x150-6up").update(qr_glyph=True)
        with mock.patch("inventory.labels.render_label_pdf", side_effect=fake_label_pdf) as render:
            self.assertEqual(plain.get(f"/api/labels/preview?template=100x150-6up&codes={box.code}").status_code, 200)
            self.assertTrue(render.call_args.args[0].qr_glyph)
            body = {"template": {k: v for k, v in design(elements=[qr_el]).items() if k != "name"}, "codes": [box.code]}
            for glyph in (True, False):
                for single in (True, False):
                    body["template"]["qr_glyph"] = glyph
                    r = post(admin, "/api/labels/preview", {**body, "single": single})
                    self.assertEqual(r.status_code, 200, r.content)
                    self.assertEqual(render.call_args.args[0].qr_glyph, glyph)
            body["template"].pop("qr_glyph")
            post(admin, "/api/labels/preview", body)
            self.assertFalse(render.call_args.args[0].qr_glyph)


@skipUnless(_weasyprint_available() and _zxing(), "Needs Pango (WeasyPrint) and zxing-cpp")
class QrGlyphPrintTests(TestCase):
    def test_built_ins_print_a_glyph_code_that_scans(self):
        from .labels import first_page_png, render_label_pdf

        zxingcpp = _zxing()
        call_command("seed_label_templates", stdout=StringIO())
        box = Box.objects.create(name="Fuses")
        place = Location.objects.create(name="Garage")
        for template in LabelTemplate.objects.all():
            template.qr_glyph = True
            single = LabelTemplate(page_width_mm=template.label_width_mm, page_height_mm=template.label_height_mm,
                                   label_width_mm=template.label_width_mm, label_height_mm=template.label_height_mm,
                                   html=template.html, css=template.css, qr_glyph=True)
            for label in (box_label(box), location_label(place)):
                with self.subTest(template=template.slug, kind=label.kind):
                    png, _, _ = first_page_png(render_label_pdf(single, [label]), max_px=1200)
                    found = zxingcpp.read_barcodes(Image.open(BytesIO(png)))
                    self.assertEqual([r.text for r in found], [label.url])


class PrepareDevCopyTests(TestCase):
    """scripts/pull-data.sh runs prepare_dev_copy on a pulled copy of the real data."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.password_file = Path(self.dir.name) / ".dev-login"
        self.real = get_user_model().objects.create_user("alice", password="alice-real-password")
        self.real_hash = self.real.password
        Client().force_login(self.real)

    def run_command(self, *args):
        call_command("prepare_dev_copy", "--password-file", str(self.password_file), *args, stdout=StringIO())

    @override_settings(DEBUG=False)
    def test_refuses_without_debug_or_the_guard_flag(self):
        with self.assertRaises(CommandError):
            self.run_command()
        self.assertEqual(Session.objects.count(), 1)
        self.assertFalse(get_user_model().objects.filter(username="dev").exists())
        self.assertFalse(self.password_file.exists())

    @override_settings(DEBUG=False)
    def test_signs_everyone_out_and_adds_a_dev_superuser(self):
        _, token = AccessToken.issue(self.real, "Claude")
        self.run_command("--i-know-this-is-a-copy")
        self.assertEqual(Session.objects.count(), 0)
        self.assertIsNone(AccessToken.authenticate(token))  # real tokens do not work on the copy
        self.real.refresh_from_db()
        self.assertEqual(self.real.password, self.real_hash)  # real users are left as they were
        dev = get_user_model().objects.get(username="dev")
        self.assertTrue(dev.is_superuser and dev.is_staff and dev.is_active)
        password = self.password_file.read_text().strip()
        self.assertTrue(dev.check_password(password))
        self.assertEqual(self.password_file.stat().st_mode & 0o777, 0o600)

    @override_settings(DEBUG=True)
    def test_with_debug_on_it_runs_and_resets_the_password_each_time(self):
        self.run_command()
        first = self.password_file.read_text().strip()
        dev = get_user_model().objects.get(username="dev")
        dev.is_superuser = False
        dev.save()
        self.run_command()
        second = self.password_file.read_text().strip()
        self.assertNotEqual(first, second)
        dev.refresh_from_db()
        self.assertTrue(dev.is_superuser and dev.check_password(second))
        self.assertEqual(get_user_model().objects.filter(username="dev").count(), 1)


class SettingsFromEnvironmentTests(SimpleTestCase):
    """EXTRA_ORIGINS and SECURE_COOKIES are for local copies; unset, production behaves as before."""

    def settings_with(self, **env):
        import os
        import subprocess
        import sys

        from django.conf import settings

        base = {k: v for k, v in os.environ.items() if k not in ("EXTRA_ORIGINS", "SECURE_COOKIES", "PUBLIC_URL", "DEBUG")}
        code = ("import json, config.settings as s; print(json.dumps([s.CSRF_TRUSTED_ORIGINS, s.EXTRA_ORIGINS, "
                "s.SESSION_COOKIE_SECURE, s.CSRF_COOKIE_SECURE]))")
        out = subprocess.run([sys.executable, "-c", code], cwd=settings.BASE_DIR, env={**base, "SECRET_KEY": "x", **env},
                             capture_output=True, text=True, check=True).stdout
        return json.loads(out)

    def test_unset_means_public_url_only_and_cookies_follow_its_scheme(self):
        self.assertEqual(self.settings_with(PUBLIC_URL="https://trove.example.com/"),
                         [["https://trove.example.com"], [], True, True])
        self.assertEqual(self.settings_with(PUBLIC_URL="http://localhost:8088"), [["http://localhost:8088"], [], False, False])

    def test_extra_origins_and_secure_cookies(self):
        self.assertEqual(
            self.settings_with(PUBLIC_URL="https://trove.example.com", SECURE_COOKIES="",
                               EXTRA_ORIGINS="https://web-x.trove.dev.localhost/, https://192.168.1.5:20001,"),
            [["https://trove.example.com", "https://web-x.trove.dev.localhost", "https://192.168.1.5:20001"],
             ["https://web-x.trove.dev.localhost", "https://192.168.1.5:20001"], False, False])
        self.assertEqual(self.settings_with(PUBLIC_URL="http://localhost:8089", SECURE_COOKIES="1")[2:], [True, True])


class LabelBatchTests(TestCase):
    """Each user's print batch: collected labels, laid out on as few sheets as possible, printed in one PDF."""

    def setUp(self):
        self.client = Client()
        self.user = get_user_model().objects.create_user("sam", password="correct horse battery")
        self.client.login(username="sam", password="correct horse battery")
        call_command("seed_label_templates", stdout=StringIO())
        self.full = LabelTemplate.objects.get(slug="100x150-full")
        self.strips = LabelTemplate.objects.get(slug="100x150-3up")
        self.squares = LabelTemplate.objects.get(slug="100x150-6up")
        self.wide = LabelTemplate.objects.get(slug="150x100-2up")
        # A design cut like the built-in strips (100×150, three 100×50 labels), so the two can share a sheet.
        self.design = LabelTemplate.objects.create(slug="my-strip", **{
            k: v for k, v in design(name="My strip", elements=[text_el()]).items()
        })
        self.garage = Location.objects.create(name="Garage", default_label_template=self.strips)
        self.unit = Location.objects.create(name="Tool unit", kind="unit", parent=self.garage)
        self.boxes = [Box.objects.create(name=f"Box {i}", location=self.unit) for i in range(8)]
        self.loose = Box.objects.create(name="Loose")

    def batch(self, client=None):
        r = (client or self.client).get("/api/label-batch")
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def add(self, *entries, client=None):
        body = {"entries": [{"type": t, "code": c, "template": s} for t, c, s in entries]}
        r = post(client or self.client, "/api/label-batch/entries", body)
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def box(self, i, template=None):
        return ("box", self.boxes[i].code, template)

    def test_login_required(self):
        self.assertEqual(Client().get("/api/label-batch").status_code, 401)
        self.assertEqual(Client().get("/api/label-batch.pdf").status_code, 401)

    def test_add_defaults_to_the_template_it_would_print_with_and_never_twice(self):
        self.assertEqual(self.batch()["entries"], [])
        b = self.add(self.box(0), self.box(1), ("location", self.unit.code, None), ("box", self.loose.code, None))
        templates = {e["code"]: e["template"] for e in b["entries"]}
        # Boxes in the garage: its default. The unit itself: also the garage's (its own label). Loose: the first template.
        self.assertEqual(templates[self.boxes[0].code], "100x150-3up")
        self.assertEqual(templates[self.unit.code], "100x150-3up")
        self.assertEqual(templates[self.loose.code], LabelTemplate.objects.first().slug)
        self.assertEqual(b["labels"], 4)
        # Again, with the same template (given or by default): nothing new. Another template: a second label.
        b = self.add(self.box(0), self.box(0, "100x150-3up"), self.box(0, "100x150-full"))
        self.assertEqual(b["labels"], 5)
        self.assertEqual(sorted(e["template"] for e in b["entries"] if e["code"] == self.boxes[0].code),
                         ["100x150-3up", "100x150-full"])
        self.assertEqual(post(self.client, "/api/label-batch/entries", {"entries": [{"type": "box", "code": "ZZZZZ"}]}).status_code, 404)
        self.assertEqual(post(self.client, "/api/label-batch/entries", {"entries": [{"type": "box", "code": self.loose.code, "template": "nope"}]}).status_code, 404)
        # Codes are found whatever their case.
        self.assertEqual(self.add(("box", self.boxes[1].code.lower(), None))["labels"], 5)

    def test_change_template_and_remove(self):
        b = self.add(self.box(0), self.box(0, "100x150-full"), self.box(1))
        first = next(e for e in b["entries"] if e["code"] == self.boxes[1].code)
        b = patch(self.client, f"/api/label-batch/entries/{first['id']}", {"template": "100x150-6up"}).json()
        self.assertEqual(next(e for e in b["entries"] if e["id"] == first["id"])["template"], "100x150-6up")
        # Changing to a template it is already in the batch with: the two become one.
        strip = next(e for e in b["entries"] if e["code"] == self.boxes[0].code and e["template"] == "100x150-3up")
        b = patch(self.client, f"/api/label-batch/entries/{strip['id']}", {"template": "100x150-full"}).json()
        self.assertEqual(b["labels"], 2)
        r = self.client.delete(f"/api/label-batch/entries/{first['id']}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual([e["code"] for e in r.json()["entries"]], [self.boxes[0].code])
        self.assertEqual(self.client.delete(f"/api/label-batch/entries/{first['id']}").status_code, 404)
        # Several at once; ids not in this batch are ignored.
        b = self.add(self.box(2), self.box(3))
        ids = [e["id"] for e in b["entries"] if e["code"] in (self.boxes[2].code, self.boxes[3].code)]
        b = post(self.client, "/api/label-batch/remove", {"ids": [*ids, 99999]}).json()
        self.assertEqual([e["code"] for e in b["entries"]], [self.boxes[0].code])

    def test_each_user_has_their_own_batch(self):
        other = Client()
        get_user_model().objects.create_user("alex", password="correct horse battery")
        other.login(username="alex", password="correct horse battery")
        mine = self.add(self.box(0))["entries"][0]
        self.add(self.box(1), self.box(2), client=other)
        self.assertEqual([e["code"] for e in self.batch()["entries"]], [self.boxes[0].code])
        self.assertEqual(self.batch(other)["labels"], 2)
        # Another user's entry cannot be changed or removed, and their clear leaves mine alone.
        self.assertEqual(other.delete(f"/api/label-batch/entries/{mine['id']}").status_code, 404)
        self.assertEqual(patch(other, f"/api/label-batch/entries/{mine['id']}", {"template": "100x150-full"}).status_code, 404)
        post(other, "/api/label-batch/clear")
        self.assertEqual(self.batch()["labels"], 1)
        self.assertIsNone(self.batch()["cleared"])

    def test_same_cut_templates_share_sheets(self):
        # 4 strips (3 a sheet) and 2 of the design cut the same way: 6 labels, 2 sheets, not 2 + 1.
        b = self.add(*(self.box(i) for i in range(4)), self.box(4, "my-strip"), self.box(5, "my-strip"))
        self.assertEqual((b["labels"], b["sheets"]), (6, 2))
        [group] = b["groups"]
        self.assertEqual((group["stock"], group["per_page"], group["sheets"], group["empty_spaces"]), ("100x150", 3, 2, 0))
        # Each template's labels together, in the order added.
        order = [next(e for e in b["entries"] if e["id"] == i)["code"] for i in group["entries"]]
        self.assertEqual(order, [b.code for b in self.boxes[:6]])

    def test_different_cuts_and_stock_sizes(self):
        b = self.add(
            self.box(0, "100x150-full"), self.box(1, "150x100-2up"), self.box(2, "100x150-6up"),
            self.box(3, "100x150-full"), self.box(4), ("location", self.unit.code, "100x150-6up"),
        )
        # Full: 2 sheets; wide strips: 1 (one empty); squares: 1 (four empty); strips: 1 (two empty).
        self.assertEqual(b["sheets"], 5)
        groups = [(g["page_width_mm"], g["page_height_mm"], g["label_width_mm"], g["labels"], g["sheets"], g["empty_spaces"]) for g in b["groups"]]
        self.assertEqual(groups, [
            (100, 150, 100, 2, 2, 0), (150, 100, 150, 1, 1, 1), (100, 150, 50, 2, 1, 4), (100, 150, 100, 1, 1, 2),
        ])
        self.assertEqual(b["stocks"], [{"stock": "100x150", "labels": 6, "sheets": 5}])

    def test_other_stock_sizes_print_together_and_separately(self):
        small = LabelTemplate.objects.create(slug="small", **design(name="Small", page_width_mm=62, page_height_mm=29, label_width_mm=62, label_height_mm=29))
        b = self.add(self.box(0, "small"), self.box(1, "100x150-full"), self.box(2, "small"), self.box(3, "150x100-2up"))
        # Same stock together, in the order it first appears.
        self.assertEqual([g["stock"] for g in b["groups"]], ["29x62", "100x150", "100x150"])
        self.assertEqual(b["stocks"], [{"stock": "29x62", "labels": 2, "sheets": 2}, {"stock": "100x150", "labels": 2, "sheets": 2}])
        self.assertEqual(small.per_page, 1)

    def test_deleted_things_disappear_and_a_deleted_template_falls_back_to_the_default(self):
        self.add(self.box(0, "my-strip"), self.box(1))
        self.boxes[1].delete()
        self.design.delete()
        [entry] = self.batch()["entries"]
        self.assertEqual((entry["code"], entry["template"], entry["template_fallback"]), (self.boxes[0].code, "100x150-3up", True))

    def test_clear_and_restore(self):
        self.add(self.box(0), self.box(1))
        b = post(self.client, "/api/label-batch/clear").json()
        self.assertEqual((b["labels"], b["cleared"]["labels"]), (0, 2))
        # Clearing an empty batch keeps the cleared one; restoring merges with what was added since.
        b = post(self.client, "/api/label-batch/clear").json()
        self.assertEqual(b["cleared"]["labels"], 2)
        self.add(self.box(1), self.box(2))
        b = post(self.client, "/api/label-batch/restore").json()
        self.assertEqual(sorted(e["code"] for e in b["entries"]), sorted(x.code for x in self.boxes[:3]))
        self.assertIsNone(b["cleared"])
        # A new clear replaces the one before.
        post(self.client, "/api/label-batch/clear")
        self.add(self.box(5))
        b = post(self.client, "/api/label-batch/clear").json()
        self.assertEqual(b["cleared"]["labels"], 1)
        # Kept for a good while, then gone.
        LabelBatchEntry.objects.update(cleared_at=timezone.now() - timedelta(days=31))
        self.assertIsNone(self.batch()["cleared"])
        self.assertFalse(LabelBatchEntry.objects.exists())

    def test_empty_batch_prints_nothing(self):
        self.assertEqual(self.client.get("/api/label-batch.pdf").status_code, 400)
        self.add(self.box(0))
        self.assertEqual(self.client.get("/api/label-batch.pdf?stock=29x62").status_code, 400)

    def pdf_pages(self, url="/api/label-batch.pdf"):
        import pypdfium2 as pdfium

        r = self.client.get(url)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r["Content-Type"], "application/pdf")
        doc = pdfium.PdfDocument(r.content)
        try:
            return [tuple(round(v / 72 * 25.4) for v in doc[i].get_size()) for i in range(len(doc))], doc[0].get_textpage().get_text_range() if len(doc) else ""
        finally:
            doc.close()

    @skipUnless(_weasyprint_available(), "WeasyPrint needs Pango")
    def test_pdf_pages_sizes_and_print_records(self):
        small = LabelTemplate.objects.create(slug="small", **design(name="Small", page_width_mm=62, page_height_mm=29, label_width_mm=62, label_height_mm=29))
        self.add(
            self.box(0), self.box(1), self.box(2, "my-strip"), self.box(3, "my-strip"),  # a shared sheet, then one more
            self.box(4, "small"), self.box(5, "150x100-2up"), self.box(6, "small"),
            ("location", self.unit.code, "100x150-full"),
        )
        b = self.batch()
        self.assertEqual(b["sheets"], 2 + 2 + 1 + 1)
        sizes, _ = self.pdf_pages()
        self.assertEqual(sizes, [(100, 150), (100, 150), (150, 100), (100, 150), (62, 29), (62, 29)])
        # Every label recorded as printed, with its own template; the batch is left as it was.
        printed = {p.box_id or p.location_id: p.template_slug for p in LabelPrint.objects.all()}
        self.assertEqual(LabelPrint.objects.count(), 8)
        self.assertEqual(printed[self.boxes[3].pk], "my-strip")
        self.assertEqual(printed[self.boxes[0].pk], "100x150-3up")
        self.assertEqual(LabelPrint.objects.get(location=self.unit).template_slug, "100x150-full")
        self.assertEqual(LabelPrint.objects.get(box=self.boxes[3]).fields["name"], "Box 3")
        self.assertEqual(LabelPrint.objects.get(box=self.boxes[3]).printed_by, self.user)
        self.assertEqual(self.batch()["labels"], 8)
        status = self.client.get(f"/api/boxes/{self.boxes[3].code}").json()["label_status"]
        self.assertEqual((status["state"], status["template"]), ("current", "my-strip"))
        # One stock size alone.
        LabelPrint.objects.all().delete()
        sizes, _ = self.pdf_pages("/api/label-batch.pdf?stock=29x62")
        self.assertEqual(sizes, [(62, 29), (62, 29)])
        self.assertEqual(LabelPrint.objects.count(), 2)

    @skipUnless(_weasyprint_available(), "WeasyPrint needs Pango")
    def test_a_shared_sheet_holds_each_label_as_its_own_template_draws_it(self):
        import pypdfium2 as pdfium

        from .labels import BatchLabel, plan_sheets, render_batch_pdf, render_label_pdf

        def pixels(pdf):
            doc = pdfium.PdfDocument(pdf)
            image = doc[0].render(scale=2, fill_color=(255, 255, 255, 255)).to_pil().convert("L")
            doc.close()
            return image

        # Two strips and one of the design on one sheet...
        groups = plan_sheets([BatchLabel(self.boxes[0], self.strips), BatchLabel(self.boxes[1], self.strips), BatchLabel(self.boxes[2], self.design)])
        self.assertEqual(len(groups[0].sheets), 1)
        shared, read = render_batch_pdf(groups)
        self.assertEqual([f["name"] for _, f in read], ["Box 0", "Box 1", "Box 2"])
        # ...look exactly like the same cells of a sheet printed with one template, cutting guides included.
        mixed = pixels(shared)
        strips = pixels(render_label_pdf(self.strips, [box_label(b) for b in self.boxes[:3]]))
        designs = pixels(render_label_pdf(self.design, [box_label(b) for b in self.boxes[:3]]))
        h = mixed.height
        top, bottom = (0, 0, mixed.width, h * 2 // 3 - 2), (0, h * 2 // 3 + 2, mixed.width, h)
        from PIL import ImageChops

        def differs(a, b, box):
            return ImageChops.difference(a.crop(box), b.crop(box)).point(lambda v: 255 if v > 64 else 0).getbbox()

        self.assertIsNone(differs(mixed, strips, top))
        self.assertIsNone(differs(mixed, designs, bottom))
