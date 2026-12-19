from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('ingestion', '0003_pipeline'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name='parsetask', name='started_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='parsetask', name='completed_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='parsetask', name='updated_at',
            field=models.DateTimeField(auto_now=True),
        ),
        migrations.AddField(
            model_name='parseartifact', name='reviewed_by',
            field=models.ForeignKey(
                blank=True, null=True, on_delete=models.PROTECT,
                related_name='reviewed_parse_artifacts',
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name='parseartifact', name='reviewed_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='parseartifact', name='review_notes',
            field=models.CharField(blank=True, max_length=500),
        ),
        migrations.AlterField(
            model_name='parseartifact', name='quality_status',
            field=models.CharField(
                choices=[
                    ('ready', '自动检查通过'), ('review', '待人工检查'),
                    ('approved', '人工通过'), ('rejected', '人工驳回'),
                ], max_length=16, default='review',
            ),
        ),
        migrations.AddConstraint(
            model_name='parsetask',
            constraint=models.UniqueConstraint(
                fields=('version', 'parser'), name='parse_task_version_parser_unique'),
        ),
        migrations.AddConstraint(
            model_name='parsetask',
            constraint=models.CheckConstraint(
                condition=models.Q(status__in=[
                    'queued', 'processing', 'review', 'done', 'failed', 'cancelled']),
                name='parse_task_status_known'),
        ),
        migrations.AddConstraint(
            model_name='parseartifact',
            constraint=models.CheckConstraint(
                condition=models.Q(quality_status__in=[
                    'ready', 'review', 'approved', 'rejected']),
                name='parse_artifact_quality_status_known'),
        ),
    ]
