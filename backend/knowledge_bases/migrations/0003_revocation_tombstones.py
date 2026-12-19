"""补回旧撤权实现删除的拒绝记录，防止继承权限复活。"""
from django.conf import settings
from django.db import migrations


def restore_revocations(apps, schema_editor):
    Change = apps.get_model('knowledge_bases', 'AccessChange')
    Grant = apps.get_model('knowledge_bases', 'AccessGrant')
    User = apps.get_model(settings.AUTH_USER_MODEL)
    database = schema_editor.connection.alias
    previous = None
    for change in Change.objects.using(database).order_by(
            'knowledge_base_id', 'subject_id', '-policy_version').iterator(chunk_size=500):
        key = (change.knowledge_base_id, change.subject_id)
        if key == previous:
            continue
        previous = key
        if change.action != 'revoke' or not User.objects.using(database).filter(pk=change.subject_id).exists():
            continue
        Grant.objects.using(database).get_or_create(
            user_id=change.subject_id, knowledge_base_id=change.knowledge_base_id,
            defaults={'role': 'reader', 'clearance': 0, 'denied': True, 'expires_at': None})


class Migration(migrations.Migration):
    dependencies = [('knowledge_bases', '0002_governance')]
    # Rollback must not re-enable historically revoked access.
    operations = [migrations.RunPython(restore_revocations, migrations.RunPython.noop)]
