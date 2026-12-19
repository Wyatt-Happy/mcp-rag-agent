from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ('documents', '0009_documentevent_claim_token'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name='documentversion', name='retention_until',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='documentversion', name='legal_hold',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='documentversion', name='legal_hold_reason',
            field=models.CharField(blank=True, default='', max_length=500),
        ),
        migrations.AddField(
            model_name='documentversion', name='legal_hold_set_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='documentversion', name='governance_revision',
            field=models.PositiveIntegerField(default=1),
        ),
        migrations.AddField(
            model_name='documentversion', name='legal_hold_set_by',
            field=models.ForeignKey(blank=True, null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name='document_versions_legal_held',
                to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddConstraint(
            model_name='documentversion',
            constraint=models.CheckConstraint(
                condition=models.Q(governance_revision__gte=1),
                name='document_version_governance_revision_positive',
            ),
        ),
        migrations.AddConstraint(
            model_name='documentversion',
            constraint=models.CheckConstraint(
                condition=models.Q(legal_hold=True)
                | (models.Q(legal_hold_reason='')
                   & models.Q(legal_hold_set_by__isnull=True)
                   & models.Q(legal_hold_set_at__isnull=True)),
                name='document_version_legal_hold_fields_consistent',
            ),
        ),
    ]
