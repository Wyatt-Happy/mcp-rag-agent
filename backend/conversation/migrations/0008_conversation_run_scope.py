from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('conversation', '0007_conversationcontroltask')]

    operations = [
        migrations.AlterField(
            model_name='conversation', name='knowledge_base',
            field=models.ForeignKey(blank=True, null=True,
                on_delete=django.db.models.deletion.PROTECT,
                to='knowledge_bases.knowledgebase')),
        migrations.AddField(
            model_name='conversationrun', name='scope_mode',
            field=models.CharField(choices=[('single', '单库'), ('auto', '自动范围')],
                                   default='single', max_length=16)),
        migrations.AddField(
            model_name='conversationrun', name='scope_snapshot',
            field=models.JSONField(blank=True, default=dict)),
    ]
