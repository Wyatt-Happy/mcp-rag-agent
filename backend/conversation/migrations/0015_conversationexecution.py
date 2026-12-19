import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('conversation', '0014_clarification_task')]

    operations = [
        migrations.CreateModel(
            name='ConversationExecution',
            fields=[
                ('run', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, primary_key=True,
                                             serialize=False, to='conversation.conversationrun')),
                ('generation', models.PositiveBigIntegerField()),
                ('lease_expires_at', models.DateTimeField()),
                ('checkpoint', models.JSONField(blank=True, default=dict)),
            ],
        ),
    ]
