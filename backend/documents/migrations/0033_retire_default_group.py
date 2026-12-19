"""The default group is retired (user decision 2026-10-30): new users start in no group.

The row and its history stay for audit; it is only switched off and never listed again.
"""
from django.db import migrations


def retire(apps, schema_editor):
    apps.get_model('documents', 'WorkspaceGroup').objects.filter(is_system=True).update(active=False)


class Migration(migrations.Migration):
    dependencies = [('documents', '0032_documents_shareable_by_default')]

    operations = [migrations.RunPython(retire, migrations.RunPython.noop)]
