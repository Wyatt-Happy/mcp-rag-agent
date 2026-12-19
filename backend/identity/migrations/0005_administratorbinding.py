import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('identity', '0004_breakglassaccount_breakglassrequest_breakglassevent_and_more'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='AdministratorBinding',
            fields=[
                ('id', models.PositiveSmallIntegerField(default=1, editable=False, primary_key=True,
                                                       serialize=False)),
                ('revision', models.PositiveBigIntegerField(default=1)),
                ('identity_revision', models.PositiveBigIntegerField()),
                ('reason', models.CharField(max_length=500)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('user', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT,
                                             related_name='administrator_binding',
                                             to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'constraints': [
                    models.CheckConstraint(condition=models.Q(pk=1),
                                           name='administrator_binding_singleton'),
                    models.CheckConstraint(condition=models.Q(revision__gte=1),
                                           name='administrator_binding_revision_positive'),
                    models.CheckConstraint(condition=models.Q(identity_revision__gte=1),
                                           name='administrator_binding_identity_revision_positive'),
                ],
            },
        ),
    ]
