from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('documents', '0024_workspace_deletion')]

    operations = [
        migrations.AddField(model_name='uploadsession', name='intake_mode',
            field=models.CharField(choices=[('scoped', '已指定知识库'), ('automatic', '自动归属')],
                                   default='scoped', max_length=16)),
        migrations.AddField(model_name='uploadsession', name='routing_status',
            field=models.CharField(blank=True, choices=[('pending', '待归属'), ('classifying', '归属判断中'),
                ('needs_admin_review', '待管理员确认'), ('assigned', '已归属'), ('failed', '已失败'),
                ('cancelled', '已取消')], default='', max_length=24)),
        migrations.AddField(model_name='uploadsession', name='routing_revision',
            field=models.PositiveBigIntegerField(default=1)),
        migrations.AddField(model_name='uploadsession', name='received_at',
            field=models.DateTimeField(blank=True, null=True)),
        migrations.AlterField(model_name='uploadsession', name='knowledge_base',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                    to='knowledge_bases.knowledgebase')),
        migrations.AlterField(model_name='uploadsession', name='status',
            field=models.CharField(choices=[('uploading', '上传中'), ('received', '已安全接收'),
                ('finished', '已完成'), ('cancelled', '已取消'), ('rejected', '已拒绝')],
                default='uploading', max_length=16)),
        migrations.RemoveConstraint(model_name='uploadsession', name='upload_client_token_unique'),
        migrations.AddConstraint(model_name='uploadsession',
            constraint=models.UniqueConstraint(fields=['user', 'knowledge_base', 'client_token'],
                condition=models.Q(client_token__isnull=False, intake_mode='scoped'),
                name='upload_client_token_unique')),
        migrations.AddConstraint(model_name='uploadsession',
            constraint=models.UniqueConstraint(fields=['user', 'client_token'],
                condition=models.Q(client_token__isnull=False, intake_mode='automatic'),
                name='upload_automatic_token_unique')),
        migrations.AddConstraint(model_name='uploadsession',
            constraint=models.CheckConstraint(condition=models.Q(routing_revision__gte=1),
                name='upload_routing_revision_positive')),
        migrations.AddConstraint(model_name='uploadsession', constraint=models.CheckConstraint(condition=(
            models.Q(intake_mode='scoped', knowledge_base__isnull=False, routing_status='')
            | (models.Q(intake_mode='automatic', process_overrides={}) & (
                models.Q(routing_status='assigned', status='finished',
                         knowledge_base__isnull=False, completed_version__isnull=False)
                | models.Q(routing_status__in=['pending', 'classifying', 'needs_admin_review', 'failed', 'cancelled'],
                           knowledge_base__isnull=True, document__isnull=True, completed_version__isnull=True,
                           status__in=['uploading', 'received', 'cancelled', 'rejected'])))),
            name='upload_intake_scope_consistent')),
        migrations.AddConstraint(model_name='uploadsession', constraint=models.CheckConstraint(condition=(
            models.Q(intake_mode='scoped') | ~models.Q(status='received')
            | models.Q(received_size=models.F('total_size'), security_status='passed', received_at__isnull=False)),
            name='upload_received_safely')),
        migrations.AddConstraint(model_name='uploadsession', constraint=models.CheckConstraint(condition=(
            models.Q(intake_mode='scoped')
            | (models.Q(status='cancelled', routing_status='cancelled')
               | models.Q(status='rejected', routing_status='failed')
               | (~models.Q(status__in=['cancelled', 'rejected'])
                  & ~models.Q(routing_status__in=['cancelled', 'failed'])))),
            name='upload_routing_terminal_consistent')),
    ]
