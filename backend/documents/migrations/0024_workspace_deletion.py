"""Passive logical-original tombstone; existing documents remain unchanged."""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('documents', '0023_group_membership_requests')]

    operations = [
        migrations.AddField(
            model_name='document', name='workspace_deleted_at',
            field=models.DateTimeField(null=True, blank=True),
        ),
    ]
