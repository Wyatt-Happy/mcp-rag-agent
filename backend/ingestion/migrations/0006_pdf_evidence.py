from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('ingestion', '0005_alter_parsetask_status')]
    operations = [
        migrations.AddField(
            model_name='parseartifact', name='processing_record',
            field=models.JSONField(default=dict)),
        migrations.AddField(
            model_name='contentchunk', name='content_kind',
            field=models.CharField(default='paragraph', max_length=32)),
        migrations.AddField(
            model_name='contentchunk', name='source_spans',
            field=models.JSONField(default=list)),
        migrations.AddField(
            model_name='contentchunk', name='section_path',
            field=models.JSONField(default=list)),
        migrations.AddField(
            model_name='contentchunk', name='table_data',
            field=models.JSONField(default=dict)),
        migrations.AddField(
            model_name='contentchunk', name='parse_artifact',
            field=models.ForeignKey(blank=True, null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name='chunks', to='ingestion.parseartifact')),
    ]
