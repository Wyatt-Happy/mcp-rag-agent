import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('operations', '0007_backup_attempt_retry'),
        ('identity', '0002_serviceaccount_serviceaccountaudit'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AlterField(
            model_name='resourcepressureevent', name='actor',
            field=models.ForeignKey(blank=True, null=True,
                on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
        migrations.AddField(
            model_name='resourcepressureevent', name='service_account',
            field=models.ForeignKey(blank=True, null=True,
                on_delete=django.db.models.deletion.PROTECT, to='identity.serviceaccount')),
        migrations.AddConstraint(
            model_name='resourcepressureevent',
            constraint=models.CheckConstraint(condition=(
                models.Q(actor__isnull=False, service_account__isnull=True)
                | models.Q(actor__isnull=True, service_account__isnull=False, action='sample')),
                name='resource_pressure_event_source')),
    ]
