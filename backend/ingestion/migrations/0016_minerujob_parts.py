from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('ingestion', '0015_security_scan_timestamp')]
    operations = [migrations.AddField(
        model_name='minerujob', name='parts', field=models.JSONField(blank=True, default=list, db_default=[])),
        migrations.AddField(model_name='parsetask', name='reused_mineru_job',
            field=models.ForeignKey(blank=True, null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name='result_replays', to='ingestion.minerujob'))]
