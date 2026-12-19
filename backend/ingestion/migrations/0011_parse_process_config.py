from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('ingestion', '0010_parsetask_resource_limits_parsetask_sandbox_record_and_more')]

    operations = [
        migrations.AddField(
            model_name='parsetask', name='config_snapshot',
            field=models.JSONField(default=dict),
        ),
        migrations.AddField(
            model_name='parsetask', name='config_version',
            field=models.CharField(default='ingestion-process-config/v1', max_length=64),
        ),
        migrations.AddField(
            model_name='parsetask', name='config_revision',
            field=models.PositiveBigIntegerField(default=1),
        ),
        migrations.AddField(
            model_name='parsetask', name='config_digest',
            field=models.CharField(blank=True, default='', max_length=64),
        ),
        migrations.AddField(
            model_name='parsetask', name='requested_overrides',
            field=models.JSONField(default=dict),
        ),
    ]
