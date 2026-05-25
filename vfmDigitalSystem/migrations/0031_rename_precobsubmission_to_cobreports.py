from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('vfmDigitalSystem', '0030_precobsubmission_account_transfer_and_more'),
    ]

    operations = [
        migrations.RenameModel(
            old_name='PreCOBSubmission',
            new_name='COBReports',
        ),
    ]