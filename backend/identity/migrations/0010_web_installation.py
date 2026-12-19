from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('identity', '0009_group_creation_capability')]
    operations = [
        migrations.AddField(model_name='identitystate', name='must_change_password',
                            field=models.BooleanField(default=False)),
        migrations.CreateModel(name='InstallationCredential', fields=[
            ('id', models.PositiveSmallIntegerField(default=1, editable=False, primary_key=True, serialize=False)),
            ('token_digest', models.CharField(max_length=64)),
            ('expires_at', models.DateTimeField()),
            ('consumed_at', models.DateTimeField(blank=True, null=True)),
        ], options={'constraints': [models.CheckConstraint(condition=models.Q(pk=1),
                                                           name='installation_credential_singleton')]}),
    ]
