from django.db import migrations


def backfill_signatory_name(apps, schema_editor):
    IncidentReport = apps.get_model("vfmDigitalSystem", "IncidentReport")
    for report in IncidentReport.objects.select_related("submitted_by").all():
        if report.signatory_name:
            continue
        submitted_by = report.submitted_by
        if submitted_by:
            full_name = submitted_by.get_full_name().strip() if hasattr(submitted_by, "get_full_name") else ""
            report.signatory_name = full_name or submitted_by.username
            report.save(update_fields=["signatory_name"])


def reverse_backfill_signatory_name(apps, schema_editor):
    IncidentReport = apps.get_model("vfmDigitalSystem", "IncidentReport")
    IncidentReport.objects.filter(signatory_name__isnull=False).update(signatory_name="")


class Migration(migrations.Migration):

    dependencies = [
        ("vfmDigitalSystem", "0014_incidentreport_signatory_name_notes"),
    ]

    operations = [
        migrations.RunPython(backfill_signatory_name, reverse_backfill_signatory_name),
    ]
