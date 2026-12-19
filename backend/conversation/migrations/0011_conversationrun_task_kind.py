from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('conversation', '0010_conversation_projects')]

    operations = [
        migrations.AddField(
            model_name='conversationrun', name='task_kind',
            field=models.CharField(max_length=16, choices=[('qa', '问答'), ('compare', '资料比较')], default='qa'),
        ),
        migrations.AddConstraint(
            model_name='conversationrun',
            constraint=models.CheckConstraint(condition=models.Q(task_kind__in=['qa', 'compare']),
                                              name='conversation_task_kind_known'),
        ),
        migrations.AddConstraint(
            model_name='conversationrun',
            constraint=models.CheckConstraint(condition=models.Q(task_kind='qa') | models.Q(scope_mode='auto'),
                                              name='conversation_compare_auto_only'),
        ),
    ]
