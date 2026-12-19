from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('documents', '0025_automatic_upload_intake')]

    operations = [
        migrations.AddField(model_name='questionexclusion', name='removed',
                            field=models.BooleanField(default=False)),
    ]
