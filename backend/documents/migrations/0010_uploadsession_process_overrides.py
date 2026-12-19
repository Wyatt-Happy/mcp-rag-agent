from django.db import migrations, models


class Migration(migrations.Migration):
    # This field is added after the governance migration branch currently
    # present in the repository.  The filename is retained for compatibility
    # with the existing working tree; the dependency defines the real order.
    dependencies = [('documents', '0011_remove_documentversion_document_version_legal_hold_fields_consistent_and_more')]
    operations = [migrations.AddField(
        model_name='uploadsession', name='process_overrides',
        field=models.JSONField(default=dict))]
