from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('documents', '0003_reliable_upload')]

    operations = [
        migrations.AddField(model_name='document', name='standard_number',
                            field=models.CharField(default='', max_length=128)),
        migrations.AddField(model_name='document', name='equipment_tag',
                            field=models.CharField(default='', max_length=128)),
        migrations.AddField(model_name='document', name='discipline',
                            field=models.CharField(default='', max_length=128)),
        migrations.AddField(model_name='document', name='content_category',
                            field=models.CharField(default='', max_length=64)),
        migrations.AddField(model_name='documentversion', name='standard_number',
                            field=models.CharField(default='', max_length=128)),
        migrations.AddField(model_name='documentversion', name='equipment_tag',
                            field=models.CharField(default='', max_length=128)),
        migrations.AddField(model_name='documentversion', name='discipline',
                            field=models.CharField(default='', max_length=128)),
        migrations.AddField(model_name='documentversion', name='content_category',
                            field=models.CharField(default='', max_length=64)),
        migrations.AddField(model_name='documentversion', name='effective_from',
                            field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name='documentversion', name='effective_to',
                            field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name='documentversion', name='metadata',
                            field=models.JSONField(default=dict)),
        migrations.AddConstraint(
            model_name='documentversion',
            constraint=models.CheckConstraint(
                condition=models.Q(effective_to__isnull=True)
                | models.Q(effective_from__isnull=True)
                | models.Q(effective_to__gte=models.F('effective_from')),
                name='document_version_effective_range',
            ),
        ),
    ]
