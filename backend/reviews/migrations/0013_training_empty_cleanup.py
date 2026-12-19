"""Empty synthetic namespace proof, quarantined before losing its ledger."""
import hashlib

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def quarantine_before_empty_proof_removal(apps, schema_editor):
    Intent = apps.get_model('reviews', 'TrainingEmptyIntent')
    Library = apps.get_model('knowledge_bases', 'KnowledgeBase')
    Change = apps.get_model('knowledge_bases', 'AccessChange')
    using = schema_editor.connection.alias
    library_ids = Intent.objects.using(using).values_list('run__dataset__knowledge_base_id', flat=True).distinct()
    for library in Library.objects.using(using).filter(pk__in=library_ids):
        intents = Intent.objects.using(using).filter(run__dataset__knowledge_base_id=library.pk).order_by('pk')
        first = intents.first()
        digest, count = hashlib.sha256(), 0
        for identity, fingerprint in intents.values_list('pk', 'binding_sha256').iterator():
            digest.update(f'{identity}:{fingerprint}\n'.encode())
            count += 1
        library.recovery_authorization_pending = True
        library.recovery_content_pending = True
        library.policy_version += 1
        library.save(using=using, update_fields=['recovery_authorization_pending',
                                               'recovery_content_pending', 'policy_version'])
        Change.objects.using(using).create(knowledge_base_id=library.pk, actor_id=first.actor_id,
            subject_id=first.actor_id, policy_version=library.policy_version, action='training_empty_cleanup_rollback',
            details={'intent_count': count, 'intents_sha256': digest.hexdigest(), 'empty_proof_lost': True})


class Migration(migrations.Migration):
    dependencies = [migrations.swappable_dependency(settings.AUTH_USER_MODEL),
                    ('documents', '0012_documentdeletion'), ('reviews', '0012_training_execution')]

    operations = [
        migrations.CreateModel(name='TrainingEmptyIntent', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('approval_revision', models.PositiveBigIntegerField()),
            ('binding', models.JSONField(default=dict)),
            ('binding_sha256', models.CharField(max_length=64)),
            ('created_at', models.DateTimeField(auto_now_add=True)),
            ('actor', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ('deletion', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='documents.documentdeletion')),
            ('execution', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='reviews.trainingexecution')),
            ('run', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='empty_cleanup_intents', to='reviews.trainingrun')),
        ], options={'constraints': [
            models.UniqueConstraint(fields=('deletion', 'run', 'approval_revision'), name='training_empty_intent_unique'),
            models.CheckConstraint(condition=models.Q(approval_revision__gte=1), name='training_empty_revision_positive'),
        ]}),
        migrations.CreateModel(name='TrainingEmptyReceipt', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('binding_sha256', models.CharField(max_length=64)),
            ('action', models.CharField(default='verified_empty', max_length=32)),
            ('object_count', models.PositiveBigIntegerField(default=0)),
            ('byte_count', models.PositiveBigIntegerField(default=0)),
            ('verified_at', models.DateTimeField()),
            ('receipt_sha256', models.CharField(max_length=64)),
            ('intent', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='empty_receipt', to='reviews.trainingemptyintent')),
        ], options={'constraints': [models.CheckConstraint(condition=models.Q(action='verified_empty', object_count=0, byte_count=0),
                                                          name='training_empty_receipt_zero')]}),
        migrations.RunPython(migrations.RunPython.noop, quarantine_before_empty_proof_removal),
    ]
