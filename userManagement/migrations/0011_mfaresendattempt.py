from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('userManagement', '0010_mfatoken'),
    ]

    operations = [
        migrations.CreateModel(
            name='MFAResendAttempt',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('attempt_number', models.IntegerField(default=1)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='mfa_resend_attempts', to='userManagement.user')),
            ],
            options={
                'db_table': 'mfa_resend_attempts',
            },
        ),
        migrations.AddIndex(
            model_name='mfaresendattempt',
            index=models.Index(fields=['-created_at'], name='mfa_resend_a_created_idx'),
        ),
    ]
