from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('ingestion', '0008_parse_generation_current')]
    operations = [
        migrations.RemoveConstraint('contentchunk', 'content_chunk_unique'),
        migrations.AddConstraint('contentchunk', models.UniqueConstraint(
            fields=('parse_artifact', 'chunk_id'), name='content_chunk_artifact_unique')),
        migrations.AddConstraint('contentchunk', models.UniqueConstraint(
            fields=('version', 'chunk_id', 'parser_version'),
            condition=models.Q(parse_artifact__isnull=True),
            name='content_chunk_legacy_unique')),
    ]
