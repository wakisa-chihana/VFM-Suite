from django.db import migrations


def fix_app_url_names(apps, schema_editor):
    App = apps.get_model("userManagement", "App")
    App.objects.filter(slug="digital-system", url_name="dashboard").update(
        url_name="vfmDigitalSystem:dashboard"
    )
    App.objects.get_or_create(
        slug="batch-processing",
        defaults={
            "name": "Batch Processing",
            "description": "Batch operations and payment workflows",
            "icon": "fas fa-layer-group",
            "url_name": "vfmBatchProcessing:dashboard",
            "color_from": "from-purple-500",
            "color_to": "to-purple-600",
            "order": 1,
            "is_active": True,
        },
    )


def reverse_fix(apps, schema_editor):
    App = apps.get_model("userManagement", "App")
    App.objects.filter(slug="digital-system", url_name="vfmDigitalSystem:dashboard").update(
        url_name="dashboard"
    )
    App.objects.filter(slug="batch-processing").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("userManagement", "0006_alter_app_color_from_alter_app_color_to"),
    ]

    operations = [
        migrations.RunPython(fix_app_url_names, reverse_fix),
    ]
