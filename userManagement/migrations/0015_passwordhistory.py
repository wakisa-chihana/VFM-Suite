import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("userManagement", "0014_user_is_locked"),
    ]

    operations = [
        migrations.CreateModel(
            name="PasswordHistory",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("password", models.CharField(max_length=128)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="password_history",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "app_label": "userManagement",
                "ordering": ["-created_at"],
            },
        ),
    ]

    def apply(self, project_state, schema_editor, collect_sql=False):
        # Skip CreateModel if the table already exists (e.g. SQLite fallback)
        from django.db import connection
        if 'userManagement_passwordhistory' not in connection.introspection.table_names():
            return super().apply(project_state, schema_editor, collect_sql=collect_sql)
        # Table exists — just update the project state without running DDL
        new_state = project_state.clone()
        for operation in self.operations:
            operation.state_forwards(self.app_label, new_state)
        return new_state
