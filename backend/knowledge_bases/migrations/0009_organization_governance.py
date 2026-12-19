from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ('knowledge_bases', '0008_projectaccesschange_projectactiongrant_and_more'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.AddField(model_name='organization', name='policy_version',
                            field=models.PositiveBigIntegerField(default=1)),
        migrations.AlterModelOptions(name='organization', options={
            'permissions': [('provision_organization', 'Can provision managed organizations')]}),
        migrations.AddConstraint(model_name='organization', constraint=models.CheckConstraint(
            condition=models.Q(policy_version__gte=1), name='organization_policy_version_positive')),
        migrations.CreateModel(name='OrganizationAccessChange', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('subject_id', models.PositiveBigIntegerField()),
            ('policy_version', models.PositiveBigIntegerField()),
            ('action', models.CharField(max_length=32)),
            ('details', models.JSONField(default=dict)),
            ('created_at', models.DateTimeField(auto_now_add=True)),
            ('actor', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ('organization', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='knowledge_bases.organization')),
        ], options={'constraints': [models.UniqueConstraint(fields=('organization', 'policy_version'),
                                    name='organization_access_change_version_unique')]}),
    ]
