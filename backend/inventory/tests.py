import json
import tempfile
from io import BytesIO

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import Client, TestCase, override_settings
from PIL import Image

from .labels import box_label, location_label, render_label_html
from .management.commands.seed_label_templates import TEMPLATES
from .models import Box, Item, LabelTemplate, Location, Photo, ShareLink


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

        found = self.client.get("/api/boxes?q=scissors").json()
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

    def test_search_finds_a_drawer_by_its_contents(self):
        Item.objects.create(location=self.drawer, name="Scissors")
        Item.objects.create(location=self.drawer, name="Tape")
        Location.objects.create(name="Scissor rack", parent=self.unit)
        box = Box.objects.create(name="Craft box", location=self.unit)
        Item.objects.create(box=box, name="Big scissors")

        found = self.client.get("/api/locations/search?q=scissor").json()
        self.assertEqual(
            [(l["path"], l["matched_items"]) for l in found],
            [("Desk unit › Drawer 2", ["Scissors"]), ("Desk unit › Scissor rack", [])],
        )
        # Boxes are still found by list_boxes, not here.
        self.assertEqual([b["code"] for b in self.client.get("/api/boxes?q=scissors").json()], [box.code])
        self.assertEqual(self.client.get("/api/locations/search?q=%20").json(), [])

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
        self.assertEqual((slotted.position, slotted.position_in), (3, "Tool unit"))
        self.assertEqual(slotted.position_text, "Slot 3 in Tool unit")
        self.assertEqual(location_label(drawer).position_text, "Slot 2 in Tool unit")
        # In a unit with two depths, "Back 3" alone would be ambiguous once the drawer is out.
        back = Location.objects.create(name="Back", parent=unit, kind="other", position=2)
        deep = box_label(Box.objects.create(name="Screws", location=back, position=3))
        self.assertEqual((deep.position, deep.position_in), (3, "Tool unit › Back"))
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
