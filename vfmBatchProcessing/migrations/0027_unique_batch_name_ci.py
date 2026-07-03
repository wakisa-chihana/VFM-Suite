# Generated manually to enforce case-insensitive unique Batch names.

from django.db import migrations, models
from django.db.models.functions import Lower


def deduplicate_batch_names(apps, schema_editor):
    Batch = apps.get_model('vfmBatchProcessing', 'Batch')

    seen = {}
    for batch in Batch.objects.order_by('created_at', 'pk'):
        original_name = (batch.name or 'Untitled Batch').strip() or 'Untitled Batch'
        key = original_name.lower()
        count = seen.get(key, 0)
        if count == 0:
            seen[key] = 1
            if batch.name != original_name:
                batch.name = original_name[:200]
                batch.save(update_fields=['name'])
            continue

        seen[key] = count + 1
        suffix = f'-{count + 1}'
        max_base_len = 200 - len(suffix)
        new_name = f'{original_name[:max_base_len]}{suffix}'
        while Batch.objects.filter(name__iexact=new_name).exclude(pk=batch.pk).exists():
            seen[key] += 1
            suffix = f'-{seen[key]}'
            max_base_len = 200 - len(suffix)
            new_name = f'{original_name[:max_base_len]}{suffix}'
        batch.name = new_name
        batch.save(update_fields=['name'])


def noop_reverse(apps, schema_editor):
    # Renaming duplicate historical batches is intentionally not reversible.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('vfmBatchProcessing', '0026_batch_batches_status_fe8fbb_idx_and_more'),
    ]

    operations = [
        migrations.RunPython(deduplicate_batch_names, noop_reverse),
        migrations.AddConstraint(
            model_name='batch',
            constraint=models.UniqueConstraint(Lower('name'), name='unique_batch_name_ci'),
        ),
    ]
