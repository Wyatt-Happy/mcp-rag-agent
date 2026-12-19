from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('documents', '0034_uploadsession_progress_hidden_at')]

    operations = [
        migrations.AlterField(
            model_name='uploadsession',
            name='status',
            field=models.CharField(choices=[
                ('uploading', '上传中'), ('received', '已接收'), ('finished', '已完成'),
                ('cancelled', '已取消'), ('rejected', '已拒绝'),
            ], default='uploading', max_length=16),
        ),
        migrations.AlterField(
            model_name='uploadsession',
            name='security_status',
            field=models.CharField(choices=[
                ('pending', '待扫描'), ('passed', '扫描通过'), ('rejected', '扫描拒绝'),
                ('unavailable', '扫描不可用'), ('not_performed', '未执行扫描'),
            ], default='pending', max_length=16),
        ),
        migrations.RemoveConstraint(model_name='uploadsession', name='upload_received_safely'),
        migrations.AddConstraint(
            model_name='uploadsession',
            constraint=models.CheckConstraint(
                condition=(models.Q(intake_mode='scoped') | ~models.Q(status='received')
                           | models.Q(received_size=models.F('total_size'), received_at__isnull=False,
                                      security_status__in=['passed', 'not_performed'])),
                name='upload_received_safely'),
        ),
    ]
