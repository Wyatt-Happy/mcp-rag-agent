from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('operations', '0002_recovery_object_checks'),
    ]

    operations = [
        migrations.CreateModel(
            name='QuotaBucket',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('scope_kind', models.CharField(choices=[('system', '系统'), ('project', '项目'), ('knowledge_base', '知识库'), ('user', '用户')], max_length=24)),
                ('scope_key', models.CharField(max_length=128)),
                ('metric', models.CharField(choices=[('original_bytes', '原文字节'), ('ocr_pages', 'OCR页数'), ('qa_concurrency', '问答并发'), ('model_tokens', '模型token'), ('external_cost', '外部费用')], max_length=32)),
                ('window_key', models.CharField(max_length=32)),
                ('limit', models.PositiveBigIntegerField()),
                ('reserved', models.PositiveBigIntegerField(default=0)),
                ('consumed', models.PositiveBigIntegerField(default=0)),
                ('enabled', models.BooleanField(default=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=('scope_kind', 'scope_key', 'metric', 'window_key'), name='unique_quota_bucket_window'), models.CheckConstraint(condition=models.Q(('limit__gte', 0)), name='quota_bucket_nonnegative_limit'), models.CheckConstraint(condition=models.Q(('reserved__gte', 0)), name='quota_bucket_nonnegative_reserved'), models.CheckConstraint(condition=models.Q(('consumed__gte', 0)), name='quota_bucket_nonnegative_consumed'), models.CheckConstraint(condition=models.Q(('reserved__lte', models.F('limit'))), name='quota_bucket_reserved_within_limit'), models.CheckConstraint(condition=models.Q(('consumed__lte', models.F('limit'))), name='quota_bucket_consumed_within_limit')],
            },
        ),
        migrations.CreateModel(
            name='QuotaReservation',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('idempotency_key', models.CharField(max_length=200, unique=True)),
                ('metric', models.CharField(choices=[('original_bytes', '原文字节'), ('ocr_pages', 'OCR页数'), ('qa_concurrency', '问答并发'), ('model_tokens', '模型token'), ('external_cost', '外部费用')], max_length=32)),
                ('amount', models.PositiveBigIntegerField()),
                ('actual_amount', models.PositiveBigIntegerField(default=0)),
                ('bucket_ids', models.JSONField()),
                ('state', models.CharField(choices=[('reserved', '已预留'), ('settled', '已结算'), ('released', '已释放')], default='reserved', max_length=16)),
                ('metadata', models.JSONField(blank=True, default=dict)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('settled_at', models.DateTimeField(blank=True, null=True)),
            ],
            options={
                'constraints': [models.CheckConstraint(condition=models.Q(('amount__gt', 0)), name='quota_reservation_positive_amount'), models.CheckConstraint(condition=models.Q(('actual_amount__lte', models.F('amount'))), name='quota_reservation_actual_within_amount'), models.CheckConstraint(condition=models.Q(('state__in', ['reserved', 'settled', 'released'])), name='quota_reservation_known_state')],
            },
        ),
    ]
