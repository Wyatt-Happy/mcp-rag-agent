from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def private_receipts(apps, schema_editor):
    if schema_editor.connection.vendor != 'postgresql':
        return
    table = 'conversation_evidencereceipt'
    user = apps.get_model(settings.AUTH_USER_MODEL)
    target = schema_editor.quote_name(user._meta.db_table)
    column = schema_editor.quote_name(user._meta.pk.column)
    schema_editor.execute(f'ALTER TABLE {table} ADD CONSTRAINT receipt_run_fk FOREIGN KEY (run_id) '
                          'REFERENCES conversation_conversationrun (id) ON DELETE CASCADE')
    schema_editor.execute(f'ALTER TABLE {table} ADD CONSTRAINT receipt_owner_fk FOREIGN KEY (owner_id) '
                          f'REFERENCES {target} ({column}) ON DELETE CASCADE')
    # Both an explicit transaction-local binding and a live owned replay are
    # required. An unset or empty setting fails closed, including after COMMIT.
    match = """
        owner_id::text = current_setting('mra.receipt_owner', true)
        AND run_id::text = current_setting('mra.receipt_run', true)
        AND EXISTS (
            SELECT 1 FROM conversation_conversationrun AS r
            JOIN conversation_conversation AS c ON c.id = r.conversation_id
            JOIN conversation_runreplay AS s ON s.run_id = r.id
            WHERE r.id = conversation_evidencereceipt.run_id
              AND c.owner_id = conversation_evidencereceipt.owner_id
              AND c.deleted_at IS NULL AND r.content_retired_at IS NULL
              AND r.status = 'completed'
        )
    """
    schema_editor.execute(f'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY')
    schema_editor.execute(f'ALTER TABLE {table} FORCE ROW LEVEL SECURITY')
    schema_editor.execute(f'CREATE POLICY evidence_read ON {table} FOR SELECT USING ({match})')
    schema_editor.execute(f'CREATE POLICY evidence_write ON {table} FOR INSERT WITH CHECK ({match})')


class Migration(migrations.Migration):
    dependencies = [
        ('conversation', '0015_conversationexecution'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(
            name='EvidenceReceipt',
            fields=[
                ('run', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, db_constraint=False, primary_key=True,
                                             related_name='+', serialize=False, to='conversation.conversationrun')),
                ('digest', models.CharField(max_length=64)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('owner', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, db_constraint=False,
                                            related_name='+', to=settings.AUTH_USER_MODEL)),
            ],
        ),
        # Reverse drops only the new table and its policies. Never disable
        # protection on a populated table, including during a rollback.
        migrations.RunPython(private_receipts, migrations.RunPython.noop),
    ]
