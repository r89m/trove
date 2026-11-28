from django.db import migrations, models

import inventory.models


def fill_codes(apps, schema_editor):
    Location = apps.get_model("inventory", "Location")
    used = set()
    for location in Location.objects.filter(code__isnull=True):
        code = inventory.models.new_box_code()
        while code in used:
            code = inventory.models.new_box_code()
        used.add(code)
        location.code = code
        location.save(update_fields=["code"])


class Migration(migrations.Migration):
    dependencies = [("inventory", "0001_initial")]

    # Three steps so that locations which already exist each get their own code.
    operations = [
        migrations.AddField(
            model_name="location",
            name="code",
            field=models.CharField(max_length=8, null=True, editable=False),
        ),
        migrations.RunPython(fill_codes, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="location",
            name="code",
            field=models.CharField(
                max_length=8, unique=True, default=inventory.models.new_box_code, editable=False
            ),
        ),
    ]
