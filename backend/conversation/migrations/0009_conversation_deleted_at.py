from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('conversation', '0008_conversation_run_scope')]

    operations = [
        migrations.AddField(
            model_name='conversation', name='deleted_at',
            field=models.DateTimeField(null=True, blank=True)),
    ]
