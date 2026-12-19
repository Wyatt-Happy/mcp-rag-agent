"""Passive immutable application deletion result; no account changes."""
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('identity', '0006_workspace_notification'),
                    migrations.swappable_dependency(settings.AUTH_USER_MODEL)]

    operations = [
        migrations.CreateModel(
            name='UserDeletion',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('user', models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                             related_name='application_deletion')),
                ('actor', models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                            related_name='user_deletions')),
                ('deleted_at', models.DateTimeField(auto_now_add=True)),
                ('reason', models.CharField(max_length=500)),
                ('identity_revision', models.PositiveBigIntegerField()),
                ('key_digest', models.CharField(max_length=64)),
                ('request_digest', models.CharField(max_length=64)),
            ],
            options={'constraints': [
                models.UniqueConstraint(fields=['actor', 'key_digest'], name='user_deletion_actor_key_unique'),
                models.CheckConstraint(condition=models.Q(identity_revision__gte=1),
                                       name='user_deletion_positive_revision'),
            ]},
        ),
    ]
