import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('documents', '0004_version_metadata'),
        ('ingestion', '0005_alter_parsetask_status'),
        ('retrieval', '0001_initial'),
    ]

    operations = [
        migrations.AddField(model_name='indexgeneration', name='parser_version',
                            field=models.CharField(default='', max_length=64)),
        migrations.AddField(model_name='indexgeneration', name='embedding_version',
                            field=models.CharField(default='', max_length=64)),
        migrations.AddField(model_name='indexgeneration', name='reranker_version',
                            field=models.CharField(default='', max_length=64)),
        migrations.AddField(model_name='indexgeneration', name='document_count',
                            field=models.PositiveIntegerField(default=0)),
        migrations.AddField(model_name='indexgeneration', name='chunk_count',
                            field=models.PositiveIntegerField(default=0)),
        migrations.AddField(model_name='indexgeneration', name='build_started_at',
                            field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name='indexgeneration', name='build_finished_at',
                            field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name='indexgeneration', name='published_at',
                            field=models.DateTimeField(blank=True, null=True)),
        migrations.AlterField(
            model_name='indexgeneration', name='status',
            field=models.CharField(
                choices=[('building', '构建中'), ('active', '已发布'),
                         ('failed', '失败'), ('superseded', '已替代')],
                default='building', max_length=16),
        ),
        migrations.AddConstraint(
            model_name='indexgeneration',
            constraint=models.CheckConstraint(
                condition=models.Q(status__in=['building', 'active', 'failed', 'superseded']),
                name='index_generation_status_known'),
        ),
        migrations.CreateModel(
            name='IndexedChunk',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True,
                                           serialize=False, verbose_name='ID')),
                ('search_text', models.TextField()),
                ('embedding', models.JSONField(default=list)),
                ('metadata', models.JSONField(default=dict)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('chunk', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                            to='ingestion.contentchunk')),
                ('generation', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                                 related_name='entries',
                                                 to='retrieval.indexgeneration')),
            ],
            options={'constraints': [models.UniqueConstraint(
                fields=('generation', 'chunk'), name='indexed_chunk_generation_unique')]},
        ),
    ]
