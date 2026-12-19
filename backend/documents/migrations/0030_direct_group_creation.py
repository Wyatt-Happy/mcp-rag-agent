from django.conf import settings
from django.db import migrations, models
import django.utils.timezone


class Migration(migrations.Migration):
    dependencies = [
        ('documents', '0029_group_request_cancellation'),
        ('identity', '0009_group_creation_capability'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='DirectGroupCreation',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False,
                                          verbose_name='ID')),
                ('name', models.CharField(max_length=200)),
                ('version_ids', models.JSONField(default=list)),
                ('request_key', models.CharField(max_length=128)),
                ('request_digest', models.CharField(max_length=64)),
                ('reason', models.CharField(blank=True, default='', max_length=500)),
                ('created_at', models.DateTimeField(default=django.utils.timezone.now)),
                ('creator', models.ForeignKey(on_delete=models.PROTECT,
                    related_name='direct_group_creations', to=settings.AUTH_USER_MODEL)),
                ('group', models.OneToOneField(on_delete=models.PROTECT,
                    related_name='direct_creation', to='documents.workspacegroup')),
            ],
            options={'constraints': [
                models.UniqueConstraint(fields=['creator', 'request_key'],
                                        name='direct_group_creation_key_unique'),
            ]},
        ),
    ]
