from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('conversation', '0005_conversation_standard_context')]
    operations = [
        migrations.AddField(
            model_name='conversationrun', name='creation_binding',
            field=models.JSONField(blank=True, default=dict)),
        migrations.AddField(
            model_name='conversationrun', name='source_state',
            field=models.CharField(max_length=16, default='unknown', choices=[
                ('unknown', '历史来源未知'), ('pending', '来源尚未冻结'),
                ('empty', '明确无来源'), ('bound', '来源已冻结')])),
        migrations.AddConstraint(
            model_name='conversationrun',
            constraint=models.CheckConstraint(
                condition=models.Q(source_state__in=['unknown', 'pending', 'empty', 'bound']),
                name='conversation_source_state_known')),
    ]
