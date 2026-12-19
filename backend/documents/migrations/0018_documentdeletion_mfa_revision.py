"""Preserve unknown historical deletion MFA; never infer it from today's identity."""
from django.db import migrations, models


def refuse_bound_reverse(apps, schema_editor):
    if apps.get_model('documents', 'DocumentDeletion').objects.using(
            schema_editor.connection.alias).filter(mfa_revision__isnull=False).exists():
        raise RuntimeError('Cannot remove deletion approval MFA truth')


class Migration(migrations.Migration):
    dependencies = [('documents', '0017_standard_proof_retirement')]
    operations = [
        migrations.AddField(model_name='documentdeletion', name='mfa_revision',
                            field=models.PositiveBigIntegerField(blank=True, null=True)),
        migrations.AddConstraint(model_name='documentdeletion', constraint=models.CheckConstraint(
            condition=models.Q(mfa_revision__isnull=True) | models.Q(mfa_revision__gte=1),
            name='document_deletion_mfa_positive')),
        migrations.RunPython(migrations.RunPython.noop, refuse_bound_reverse),
    ]
