import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('userManagement', '0017_hash_mfa_token_code'),
    ]

    operations = [
        # Add last_used_at to TrustedDevice
        migrations.AddField(
            model_name='trusteddevice',
            name='last_used_at',
            field=models.DateTimeField(blank=True, db_index=True, null=True),
        ),
        # Create TrustAuditLog
        migrations.CreateModel(
            name='TrustAuditLog',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('event', models.CharField(
                    choices=[
                        ('granted', 'Trust granted'),
                        ('used', 'Trust used (MFA skipped)'),
                        ('expired', 'Trust expired'),
                        ('revoked', 'Trust revoked'),
                        ('revoked_all', 'All devices revoked'),
                        ('suspicious', 'Suspicious activity \u2014 trust revoked'),
                    ],
                    db_index=True,
                    max_length=20,
                )),
                ('ip_address', models.GenericIPAddressField(blank=True, null=True)),
                ('user_agent', models.CharField(blank=True, max_length=500)),
                ('detail', models.CharField(blank=True, max_length=255)),
                ('created_at', models.DateTimeField(db_index=True, default=django.utils.timezone.now)),
                (
                    'user',
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name='trust_audit_logs',
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                'db_table': 'trust_audit_logs',
                'ordering': ['-created_at'],
            },
        ),
    ]
