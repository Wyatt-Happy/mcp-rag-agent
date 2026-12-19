from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('identity', '0008_voluntary_mfa')]

    operations = [
        migrations.AddField(model_name='identitystate', name='can_create_group',
                            field=models.BooleanField(default=False)),
    ]
