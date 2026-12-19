"""Uploads need no review, so a document is shareable by its uploader; nothing ever set this flag."""
from django.db import migrations, models


def allow_sharing(apps, schema_editor):
    apps.get_model('documents', 'Document').objects.filter(sharing_allowed=False).update(sharing_allowed=True)


class Migration(migrations.Migration):
    dependencies = [('documents', '0031_upload_model_dependencies')]

    operations = [
        migrations.AlterField(model_name='document', name='sharing_allowed', field=models.BooleanField(default=True)),
        migrations.RunPython(allow_sharing, migrations.RunPython.noop),
    ]
