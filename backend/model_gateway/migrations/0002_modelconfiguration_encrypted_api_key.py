from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('model_gateway', '0001_initial')]
    operations = [migrations.AddField(model_name='modelconfiguration',
        name='encrypted_api_key', field=models.BinaryField(default=bytes, editable=False))]
