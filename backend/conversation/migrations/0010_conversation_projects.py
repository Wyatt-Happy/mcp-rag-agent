import conversation.models
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ('conversation', '0009_conversation_deleted_at'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='ConversationProject',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True,
                                          serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=160)),
                ('scope_definition', models.JSONField(default=conversation.models.default_conversation_scope)),
                ('revision', models.PositiveBigIntegerField(default=1)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('deleted_at', models.DateTimeField(blank=True, null=True)),
                ('owner', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                            related_name='conversation_projects', to=settings.AUTH_USER_MODEL)),
            ],
            options={'constraints': [models.CheckConstraint(
                condition=models.Q(revision__gte=1), name='conversation_project_revision_positive')]},
        ),
        migrations.AddField(
            model_name='conversation', name='conversation_project',
            field=models.ForeignKey(blank=True, null=True,
                                    on_delete=django.db.models.deletion.PROTECT,
                                    related_name='conversations', to='conversation.conversationproject'),
        ),
        migrations.AddField(
            model_name='conversation', name='scope_definition',
            field=models.JSONField(default=conversation.models.default_conversation_scope),
        ),
        migrations.AddField(
            model_name='conversation', name='revision',
            field=models.PositiveBigIntegerField(default=1),
        ),
        migrations.AddConstraint(
            model_name='conversation',
            constraint=models.CheckConstraint(condition=models.Q(revision__gte=1),
                                              name='conversation_revision_positive'),
        ),
    ]
