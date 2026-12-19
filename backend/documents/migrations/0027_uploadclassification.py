from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('documents', '0026_questionexclusion_removed')]

    operations = [
        migrations.CreateModel(
            name='UploadClassification',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('owner_identity_revision', models.PositiveBigIntegerField()),
                ('owner_managed_revision', models.PositiveBigIntegerField(blank=True, null=True)),
                ('attempts', models.PositiveSmallIntegerField(default=0)),
                ('source_revision', models.PositiveBigIntegerField(blank=True, null=True)),
                ('claim_token', models.CharField(blank=True, default='', max_length=32)),
                ('locked_until', models.DateTimeField(blank=True, null=True)),
                ('next_attempt_at', models.DateTimeField(blank=True, null=True)),
                ('machine_binding', models.JSONField(blank=True, default=dict)),
                ('result', models.JSONField(blank=True, default=dict)),
                ('attempt_history', models.JSONField(blank=True, default=list)),
                ('last_error', models.CharField(blank=True, default='', max_length=64)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('upload_session', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT,
                    related_name='classification', to='documents.uploadsession')),
            ],
            options={'constraints': [
                models.CheckConstraint(condition=models.Q(attempts__lte=2),
                    name='upload_classification_attempt_bound'),
                models.CheckConstraint(condition=models.Q(owner_identity_revision__gte=1),
                    name='upload_classification_owner_revision'),
                models.CheckConstraint(condition=models.Q(owner_managed_revision__isnull=True)
                    | models.Q(owner_managed_revision__gte=1), name='upload_classification_managed_revision'),
                models.CheckConstraint(condition=models.Q(source_revision__isnull=True)
                    | models.Q(source_revision__gte=1), name='upload_classification_source_revision'),
                models.CheckConstraint(condition=(
                    models.Q(claim_token='', locked_until__isnull=True, source_revision__isnull=True)
                    | models.Q(claim_token__regex=r'^[0-9a-f]{32}$', locked_until__isnull=False,
                               source_revision__isnull=False, attempts__gte=1)),
                    name='upload_classification_claim_fields'),
            ]},
        ),
    ]
