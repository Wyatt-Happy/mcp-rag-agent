import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('knowledge_graph', '0008_graph_linking')]

    operations = [
        migrations.CreateModel(
            name='GraphBatchReceipt',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('number', models.PositiveIntegerField()),
                ('payload', models.TextField()),
                ('updated_at', models.DateTimeField(auto_now=True, db_index=True)),
                ('extraction', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE,
                                                related_name='batch_receipts', to='knowledge_graph.graphextraction')),
            ],
            options={'constraints': [models.UniqueConstraint(
                fields=('extraction', 'number'), name='graph_extraction_batch_unique')]},
        ),
    ]
