from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('model_gateway', '0003_model_availability')]
    operations = [migrations.CreateModel(
        name='ModelDependencyInvalidation',
        fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('purpose', models.CharField(max_length=32)),
            ('retired', models.JSONField()),
            ('after_run_id', models.PositiveBigIntegerField(default=0)),
            ('after_generation_id', models.PositiveBigIntegerField(default=0)),
            ('after_upload_id', models.PositiveBigIntegerField(default=0)),
            ('completed_at', models.DateTimeField(blank=True, null=True)),
            ('created_at', models.DateTimeField(auto_now_add=True)),
        ],
    )]
