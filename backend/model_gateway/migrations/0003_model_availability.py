from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('model_gateway', '0002_modelconfiguration_encrypted_api_key')]
    operations = [migrations.CreateModel(
        name='ModelAvailability',
        fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('is_open', models.BooleanField(default=False)),
            ('revision', models.PositiveBigIntegerField(default=0)),
            ('verified_digest', models.CharField(max_length=64, blank=True, default='')),
            ('verified_at', models.DateTimeField(null=True, blank=True)),
            ('profile', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT,
                related_name='availability', to='model_gateway.modelconfiguration')),
        ],
    )]
