from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('retrieval', '0004_one_active_generation')]

    operations = [
        migrations.AddField(
            model_name='indexgeneration', name='context_version',
            field=models.CharField(blank=True, default='', max_length=64)),
        migrations.AddField(
            model_name='indexgeneration', name='context_template_version',
            field=models.CharField(blank=True, default='', max_length=64)),
        migrations.AddField(
            model_name='indexedchunk', name='context_text',
            field=models.TextField(blank=True, default='')),
        migrations.AddField(
            model_name='indexedchunk', name='context_source_ids',
            field=models.JSONField(default=list)),
        migrations.AddField(
            model_name='indexedchunk', name='context_metadata',
            field=models.JSONField(default=dict)),
    ]
