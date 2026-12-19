from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('documents', '0004_version_metadata')]
    operations = [
        migrations.AlterField(model_name='document', name='standard_number',
                              field=models.CharField(blank=True, default='', max_length=128)),
        migrations.AlterField(model_name='document', name='equipment_tag',
                              field=models.CharField(blank=True, default='', max_length=128)),
        migrations.AlterField(model_name='document', name='discipline',
                              field=models.CharField(blank=True, default='', max_length=128)),
        migrations.AlterField(model_name='document', name='content_category',
                              field=models.CharField(blank=True, default='', max_length=64)),
        migrations.AlterField(model_name='documentversion', name='standard_number',
                              field=models.CharField(blank=True, default='', max_length=128)),
        migrations.AlterField(model_name='documentversion', name='equipment_tag',
                              field=models.CharField(blank=True, default='', max_length=128)),
        migrations.AlterField(model_name='documentversion', name='discipline',
                              field=models.CharField(blank=True, default='', max_length=128)),
        migrations.AlterField(model_name='documentversion', name='content_category',
                              field=models.CharField(blank=True, default='', max_length=64)),
    ]
