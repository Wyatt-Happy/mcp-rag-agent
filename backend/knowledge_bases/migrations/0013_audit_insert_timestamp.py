"""Only change future inserts; never rewrite historical timestamps or digests."""
from django.db import migrations, models
import django.utils.timezone


class Migration(migrations.Migration):
    dependencies = [('knowledge_bases', '0012_scope_provision_candidate')]
    operations = [
        migrations.AlterField(
            model_name='organizationaccesschange', name='created_at',
            field=models.DateTimeField(default=django.utils.timezone.now, editable=False)),
        migrations.AlterField(
            model_name='projectaccesschange', name='created_at',
            field=models.DateTimeField(default=django.utils.timezone.now, editable=False)),
        migrations.AlterField(
            model_name='accesschange', name='created_at',
            field=models.DateTimeField(default=django.utils.timezone.now, editable=False)),
    ]
