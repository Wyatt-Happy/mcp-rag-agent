import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('conversation', '0013_run_clarification')]

    operations = [
        migrations.AddField(
            model_name='conversationclarification',
            name='task_id',
            field=models.PositiveSmallIntegerField(default=0, db_default=0),
        ),
        migrations.AlterField(
            model_name='conversationclarification',
            name='run',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                    related_name='clarification_request', to='conversation.conversationrun'),
        ),
        migrations.AddConstraint(
            model_name='conversationclarification',
            constraint=models.UniqueConstraint(fields=('run', 'task_id'), name='clarification_run_task_unique'),
        ),
        migrations.AddConstraint(
            model_name='conversationclarification',
            constraint=models.UniqueConstraint(fields=('run',), condition=models.Q(state='pending'),
                                               name='clarification_one_pending_per_run'),
        ),
    ]
