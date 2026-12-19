from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('knowledge_bases', '0005_processing_config')]

    operations = [
        migrations.AddField(
            model_name='accessrequest',
            name='policy_version',
            field=models.PositiveBigIntegerField(default=1),
        ),
        migrations.AddField(
            model_name='accessrequest',
            name='reason',
            field=models.CharField(blank=True, default='', max_length=500),
        ),
        migrations.RemoveConstraint(
            model_name='accessrequest',
            name='access_request_status_known',
        ),
        migrations.AddConstraint(
            model_name='accessrequest',
            constraint=models.CheckConstraint(
                condition=models.Q(
                    status__in=['pending', 'approved', 'rejected', 'cancelled', 'expired']
                ),
                name='access_request_status_known',
            ),
        ),
        migrations.AddConstraint(
            model_name='accessrequest',
            constraint=models.CheckConstraint(
                condition=models.Q(policy_version__gte=1),
                name='access_request_policy_version_positive',
            ),
        ),
    ]
