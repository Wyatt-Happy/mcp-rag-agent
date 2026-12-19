from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('ingestion', '0007_parsetask_attempt')]
    operations = [
        migrations.AddField('parsetask', 'generation', models.PositiveIntegerField(default=1)),
        migrations.AddField('contentchunk', 'is_current', models.BooleanField(default=True)),
        migrations.RemoveConstraint('parsetask', 'parse_task_version_parser_unique'),
        migrations.AddConstraint('parsetask', models.UniqueConstraint(
            fields=('version', 'parser', 'generation'),
            name='parse_task_version_parser_generation_unique')),
        migrations.RemoveConstraint('contentchunk', 'content_chunk_unique'),
        migrations.AddConstraint('contentchunk', models.UniqueConstraint(
            fields=('version', 'chunk_id', 'parser_version'), name='content_chunk_unique')),
    ]
