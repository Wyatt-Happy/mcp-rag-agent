from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('ingestion', '0002_contentchunk')]

    operations = [
        migrations.CreateModel(
            name='ParseArtifact',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('source_sha256', models.CharField(max_length=64)),
                ('parser_version', models.CharField(max_length=64)),
                ('render_version', models.CharField(blank=True, max_length=64)),
                ('quality_status', models.CharField(default='review', max_length=16)),
                ('quality_flags', models.JSONField(default=list)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('task', models.OneToOneField(on_delete=models.PROTECT, to='ingestion.parsetask')),
            ],
        ),
        migrations.AddField(model_name='contentchunk', name='parser_version', field=models.CharField(default='unknown', max_length=64)),
        migrations.AddField(model_name='contentchunk', name='ordinal', field=models.PositiveIntegerField(default=0)),
    ]
