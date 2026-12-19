from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('ingestion', '0004_parse_lifecycle')]

    operations = [migrations.AlterField(
        model_name='parsetask', name='status',
        field=models.CharField(
            choices=[
                ('queued', '排队'), ('processing', '处理中'),
                ('review', '待审核'), ('done', '完成'),
                ('failed', '失败'), ('cancelled', '已取消'),
            ], default='queued', max_length=16,
        ),
    )]
