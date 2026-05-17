from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('vfmDigitalSystem', '0017_alter_incidentreport_ir_ref_no'),
    ]

    operations = [
        migrations.AddField(
            model_name='incidentreport',
            name='is_trashed',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='incidentreport',
            name='trashed_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddIndex(
            model_name='incidentreport',
            index=models.Index(fields=['is_trashed', '-created_at'], name='ir_trashed_created_idx'),
        ),
    ]